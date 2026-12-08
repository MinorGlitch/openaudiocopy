#include "mmc.hpp"
#include <array>
#include <cstdio>
#include <thread>

namespace oac::mmc {
namespace {
using namespace std::chrono_literals;

constexpr auto ordinary_timeout = 30s;
constexpr auto write_timeout = 120s;
// How long a drive may stay busy with earlier data before a write fails.
constexpr auto busy_limit = 120s;

void put16(Bytes& cdb, std::size_t at, std::uint32_t value) {
    cdb[at] = static_cast<std::uint8_t>(value >> 8);
    cdb[at + 1] = static_cast<std::uint8_t>(value);
}

void put32(Bytes& cdb, std::size_t at, std::uint32_t value) {
    put16(cdb, at, value >> 16);
    put16(cdb, at + 2, value & 0xffff);
}

std::size_t declared_length(const std::uint8_t* bytes, std::size_t received, std::size_t minimum) {
    if (!bytes || received < minimum || received > 65536) {
        return 0;
    }
    auto declared = static_cast<std::size_t>(bytes[0]) * 256 + bytes[1] + 2;
    return declared < minimum || declared > received ? 0 : declared;
}

const char* sense_key_name(std::uint8_t key) {
    static constexpr std::array<const char*, 16> names{"No sense", "Recovered error", "Not ready",
        "Medium error", "Hardware error", "Illegal request", "Unit attention", "Data protect",
        "Blank check", "Vendor specific", "Copy aborted", "Aborted command", "Obsolete",
        "Volume overflow", "Miscompare", "Reserved"};
    return names[key & 15];
}
}  // namespace

std::int64_t sector(int minute, int second, int frame) {
    if (minute > 99 || second >= 60 || frame >= 75) {
        throw std::runtime_error("Invalid CD time");
    }
    std::int64_t value = (minute * 60 + second) * 75 + frame - session_pregap;
    return minute >= 90 ? value - msf_cycle : value;
}

std::string msf_text(std::int64_t value) {
    auto time = value + session_pregap;
    if (time < 0) {
        time += msf_cycle;
    }
    char text[16];
    std::snprintf(text, sizeof(text), "%02d:%02d:%02d", static_cast<int>(time / sectors_per_minute),
        static_cast<int>(time / 75 % 60), static_cast<int>(time % 75));
    return text;
}

DiscInformation parse_disc_information(const std::uint8_t* bytes, std::size_t received) {
    if (!declared_length(bytes, received, 24)) {
        throw std::runtime_error("Incomplete disc information");
    }
    DiscInformation result;
    switch (bytes[2] & 3) {
        case 0:
            result.status = DiscInformation::Status::empty;
            break;
        case 1:
            result.status = DiscInformation::Status::open;
            break;
        case 2:
            result.status = DiscInformation::Status::finished;
            break;
        default:
            break;
    }
    result.erasable = (bytes[2] & 0x10) != 0;
    // The session count includes the empty session an open disc has room for;
    // its first track is the number the next track gets. A drive interrupted
    // during a write reports that session as incomplete instead: it is not
    // complete, and it leaves no room for another.
    int sessions = bytes[4] | (received > 9 ? bytes[9] << 8 : 0);
    int last_session = (bytes[2] >> 2) & 3;
    result.session_incomplete = last_session == 1;
    result.sessions = last_session == 3 ? sessions : sessions - 1;
    result.next_track = bytes[5] | (received > 10 ? bytes[10] << 8 : 0);
    result.disc_type = bytes[8];
    result.next_lead_in = sector(bytes[17], bytes[18], bytes[19]);
    result.last_lead_out = sector(bytes[21], bytes[22], bytes[23]);
    return result;
}

Json disc_details(const DiscInformation& information) {
    Json result = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}, {"sessions", 0}, {"last_track", 0}, {"next_lead_in", nullptr}};
    switch (information.status) {
        case DiscInformation::Status::empty:
            result["status"] = "empty";
            result["used"] = 0;
            break;
        case DiscInformation::Status::open:
            result["status"] = "open";
            result["sessions"] = information.sessions;
            result["last_track"] = information.next_track - 1;
            if (information.sessions > 0 && !information.session_incomplete) {
                result["next_lead_in"] = information.next_lead_in;
            }
            break;
        case DiscInformation::Status::finished:
            result["status"] = "finished";
            break;
        default:
            break;
    }
    switch (information.disc_type) {
        case 0x00:
            result["disc_type"] = "CD-DA or CD-ROM";
            break;
        case 0x10:
            result["disc_type"] = "CD-I";
            break;
        case 0x20:
            result["disc_type"] = "CD-ROM XA";
            break;
        default:
            break;
    }
    return result;
}

std::optional<Atip> parse_atip(const std::uint8_t* bytes, std::size_t received) {
    if (!declared_length(bytes, received, 16)) {
        return std::nullopt;
    }
    int minute = bytes[8], second = bytes[9], frame = bytes[10];
    // Pressed discs answer with no valid lead-in.
    if (minute < 90 || minute > 99 || second >= 60 || frame >= 75) {
        return std::nullopt;
    }
    Atip atip;
    atip.lead_in = sector(minute, second, frame);
    atip.last_lead_out = sector(bytes[12], bytes[13], bytes[14]);
    atip.writing_power = bytes[4];
    return atip;
}

Mastering parse_mastering(std::uint8_t flags) {
    Mastering result;
    result.session_at_once = flags & 0x20;
    result.raw_multisession = flags & 0x10;
    result.raw = flags & 0x08;
    result.test_write = flags & 0x04;
    result.subcode = flags & 0x01;
    return result;
}

std::string Sense::text() const {
    char codes[16];
    std::snprintf(codes, sizeof(codes), "[%X %02X %02X]", key, code, qualifier);
    return std::string(codes) + " " + sense_key_name(key) + ".";
}

Sense parse_sense(const std::uint8_t* bytes, std::size_t received) {
    Sense sense;
    if (!bytes || received < 4) {
        return sense;
    }
    auto format = bytes[0] & 0x7f;
    if (format == 0x72 || format == 0x73) {
        sense.key = bytes[1] & 15;
        sense.code = bytes[2];
        sense.qualifier = bytes[3];
    } else if (received >= 14) {
        sense.key = bytes[2] & 15;
        sense.code = bytes[12];
        sense.qualifier = bytes[13];
    }
    return sense;
}

void Drive::test_unit_ready() {
    transport_.execute(Bytes(6), Direction::none, nullptr, 0, ordinary_timeout, "TEST UNIT READY");
}

DiscInformation Drive::disc_information() {
    Bytes cdb(10);
    cdb[0] = 0x51;
    std::array<std::uint8_t, 34> data{};
    put16(cdb, 7, static_cast<std::uint32_t>(data.size()));
    transport_.execute(
        cdb, Direction::in, data.data(), data.size(), ordinary_timeout, "READ DISC INFORMATION");
    return parse_disc_information(data.data(), data.size());
}

std::optional<Atip> Drive::atip() {
    // READ TOC/PMA/ATIP: MSF addresses, ATIP format.
    Bytes cdb(10);
    cdb[0] = 0x43;
    cdb[1] = 0x02;
    cdb[2] = 0x04;
    std::array<std::uint8_t, 28> data{};
    put16(cdb, 7, static_cast<std::uint32_t>(data.size()));
    transport_.execute(cdb, Direction::in, data.data(), data.size(), ordinary_timeout, "READ ATIP");
    return parse_atip(data.data(), data.size());
}

Mastering Drive::mastering() {
    // GET CONFIGURATION for one feature, 002Eh. The flags follow the 8-byte
    // header and the 4-byte feature header.
    Bytes cdb(10);
    cdb[0] = 0x46;
    cdb[1] = 0x02;
    put16(cdb, 2, 0x002e);
    std::array<std::uint8_t, 16> data{};
    put16(cdb, 7, static_cast<std::uint32_t>(data.size()));
    transport_.execute(
        cdb, Direction::in, data.data(), data.size(), ordinary_timeout, "GET CONFIGURATION");
    bool listed = data[8] == 0x00 && data[9] == 0x2e && data[11] >= 4;
    return listed ? parse_mastering(data[12]) : Mastering{};
}

Bytes Drive::mode_sense(int page) {
    Bytes cdb(10);
    cdb[0] = 0x5a;
    cdb[2] = static_cast<std::uint8_t>(page & 0x3f);
    Bytes data(256);
    put16(cdb, 7, static_cast<std::uint32_t>(data.size()));
    transport_.execute(
        cdb, Direction::in, data.data(), data.size(), ordinary_timeout, "MODE SENSE");
    // The page follows the 8-byte header and any block descriptors.
    std::size_t length = declared_length(data.data(), data.size(), 10);
    std::size_t offset = 8 + (static_cast<std::size_t>(data[6]) * 256 + data[7]);
    if (!length || offset + 2 > length || (data[offset] & 0x3f) != page) {
        throw std::runtime_error("The recorder returned no write parameters");
    }
    std::size_t page_length = static_cast<std::size_t>(data[offset + 1]) + 2;
    if (offset + page_length > length) {
        throw std::runtime_error("Incomplete write parameters");
    }
    auto start = data.begin() + static_cast<std::ptrdiff_t>(offset);
    return Bytes(start, start + static_cast<std::ptrdiff_t>(page_length));
}

void Drive::mode_select(const Bytes& page) {
    Bytes parameters(8);
    parameters.insert(parameters.end(), page.begin(), page.end());
    Bytes cdb(10);
    cdb[0] = 0x55;
    cdb[1] = 0x10;  // page format
    put16(cdb, 7, static_cast<std::uint32_t>(parameters.size()));
    transport_.execute(
        cdb, Direction::out, parameters.data(), parameters.size(), ordinary_timeout, "MODE SELECT");
}

void Drive::set_write_speed(std::int64_t kbps) {
    // SET CD SPEED in kB/s; 0xFFFF asks for the maximum.
    Bytes cdb(12);
    cdb[0] = 0xbb;
    put16(cdb, 2, 0xffff);
    put16(cdb, 4, kbps > 0 && kbps < 0xffff ? static_cast<std::uint32_t>(kbps) : 0xffff);
    transport_.execute(cdb, Direction::none, nullptr, 0, ordinary_timeout, "SET CD SPEED");
}

void Drive::write(std::int64_t first, int count, const char* data, int block_bytes) {
    Bytes cdb(10);
    cdb[0] = 0x2a;
    // A lead-in address is negative: two's complement, as MMC expects.
    put32(cdb, 2, static_cast<std::uint32_t>(static_cast<std::int32_t>(first)));
    put16(cdb, 7, static_cast<std::uint32_t>(count));
    auto* bytes = reinterpret_cast<std::uint8_t*>(const_cast<char*>(data));
    auto size = static_cast<std::size_t>(count) * static_cast<std::size_t>(block_bytes);
    auto deadline = std::chrono::steady_clock::now() + busy_limit;
    for (;;) {
        try {
            transport_.execute(cdb, Direction::out, bytes, size, write_timeout, "WRITE");
            return;
        } catch (const CommandError& error) {
            if (!error.sense.busy() || std::chrono::steady_clock::now() > deadline) {
                throw;
            }
            std::this_thread::sleep_for(20ms);
        }
    }
}

void Drive::synchronize_cache() {
    Bytes cdb(10);
    cdb[0] = 0x35;
    cdb[1] = 0x02;  // return at once; wait_until_ready follows it
    transport_.execute(cdb, Direction::none, nullptr, 0, ordinary_timeout, "SYNCHRONIZE CACHE");
}

void Drive::prevent_removal(bool prevent) {
    Bytes cdb(6);
    cdb[0] = 0x1e;
    cdb[4] = prevent ? 1 : 0;
    transport_.execute(
        cdb, Direction::none, nullptr, 0, ordinary_timeout, "PREVENT ALLOW MEDIUM REMOVAL");
}

void Drive::wait_until_ready(std::chrono::seconds limit) {
    auto deadline = std::chrono::steady_clock::now() + limit;
    for (;;) {
        try {
            test_unit_ready();
            return;
        } catch (const CommandError& error) {
            if (!error.sense.busy() || std::chrono::steady_clock::now() > deadline) {
                throw;
            }
            std::this_thread::sleep_for(1s);
        }
    }
}

Bytes raw_write_parameters(const Bytes& current, bool test_write, bool leave_open) {
    if (current.size() < 16) {
        throw std::runtime_error("The recorder's write parameters are incomplete");
    }
    Bytes page = current;
    page[0] &= 0x3f;
    // Buffer underrun protection, test write, write type 3: raw.
    page[2] = static_cast<std::uint8_t>(0x40 | (test_write ? 0x10 : 0) | 0x03);
    // Multi-session 11b lets another session follow; 00b closes the disc. The
    // lead-in written with the data says the same.
    page[3] = leave_open ? 0xc0 : 0x00;
    // Data block type 3: 2352 bytes and 96 bytes of raw P-W subchannel.
    page[4] = 0x03;
    page[5] = 0;
    page[7] = 0;
    // Session format 00h: CD-DA or CD-ROM.
    page[8] = 0x00;
    page[14] = 0;
    page[15] = static_cast<std::uint8_t>(session_pregap);
    return page;
}
}  // namespace oac::mmc
