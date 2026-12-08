#include "raw_image.hpp"
#include <algorithm>
#include <cstring>

namespace oac {
namespace {
// Q subchannel ADR values: position, catalog number, ISRC, and mode 5, the
// multi-session pointers in a lead-in.
constexpr unsigned char adr_position = 1, adr_catalog = 2, adr_isrc = 3, adr_mode5 = 5;
// Lead-in TOC points beyond the tracks.
constexpr unsigned char point_first = 0xa0, point_last = 0xa1, point_lead_out = 0xa2,
                        point_next_session = 0xb0, point_disc = 0xc0;
constexpr unsigned char lead_out_track = 0xaa;

unsigned char bcd(std::int64_t number) {
    if (number < 0 || number > 99) {
        throw std::runtime_error("CD time exceeds the address range");
    }
    return static_cast<unsigned char>((number / 10) * 16 + number % 10);
}

// A duration as minutes, seconds and frames.
void msf(unsigned char* destination, std::int64_t sectors) {
    destination[0] = bcd(sectors / sectors_per_minute);
    destination[1] = bcd(sectors / 75 % 60);
    destination[2] = bcd(sectors % 75);
}

// A disc address as the absolute time Q carries: sector zero is 00:02:00, and
// the first lead-in counts up to 99:59:74 just before 00:00:00.
void address(unsigned char* destination, std::int64_t sector) {
    auto time = sector + session_pregap;
    msf(destination, time < 0 ? time + msf_cycle : time);
}

void crc(unsigned char* data, std::size_t length) {
    std::uint16_t value = 0;
    for (std::size_t i = 0; i < length; ++i) {
        value ^= static_cast<std::uint16_t>(data[i]) << 8;
        for (int bit = 0; bit < 8; ++bit) {
            value = static_cast<std::uint16_t>((value << 1) ^ ((value & 0x8000) ? 0x1021 : 0));
        }
    }
    value = static_cast<std::uint16_t>(~value);
    data[length] = static_cast<unsigned char>(value >> 8);
    data[length + 1] = static_cast<unsigned char>(value & 255);
}

// The CONTROL nibble, above the ADR nibble: copy permitted and pre-emphasis.
unsigned char control(const Track& track) {
    return static_cast<unsigned char>((track.copy ? 0x20 : 0) | (track.emphasis ? 0x10 : 0));
}

// CD-Text: the album is item 0, tracks their own numbers.
void add_text(std::vector<TextPack>& packs, int type, const std::vector<std::string>& values,
    int first_track) {
    auto number = [first_track](std::size_t item) {
        return item == 0 ? 0 : first_track + static_cast<int>(item) - 1;
    };
    std::size_t item = 0, position = 0;
    while (item < values.size()) {
        TextPack pack{};
        pack[0] = static_cast<unsigned char>(type);
        pack[1] = static_cast<unsigned char>(number(item));
        pack[2] = static_cast<unsigned char>(packs.size());
        pack[3] = static_cast<unsigned char>(std::min<std::size_t>(position, 15));
        for (std::size_t i = 4; i < 16 && item < values.size(); ++i) {
            if (position == values[item].size()) {
                ++item;
                position = 0;
            } else {
                pack[i] = static_cast<unsigned char>(values[item][position++]);
            }
        }
        if (packs.size() >= 253) {
            throw std::runtime_error("The project's CD-Text is too large for a CD");
        }
        crc(pack.data(), 16);
        packs.push_back(pack);
    }
}

void identification(std::array<unsigned char, 12>& q, const std::string& code, bool isrc) {
    if (isrc) {
        // Five six-bit letters/digits, two reserved bits, then seven BCD digits.
        std::uint32_t prefix = 0;
        for (std::size_t i = 0; i < 5; ++i) {
            auto c = code[i];
            prefix = (prefix << 6) | static_cast<unsigned>(c >= 'A' ? c - 'A' + 17 : c - '0');
        }
        prefix <<= 2;
        for (std::size_t i = 0; i < 4; ++i) {
            q[1 + i] = (prefix >> (24 - 8 * i)) & 255;
        }
        for (std::size_t i = 0; i < 7; ++i) {
            q[5 + i / 2] |= static_cast<unsigned char>((code[5 + i] - '0') << (i % 2 ? 0 : 4));
        }
    } else {
        for (std::size_t i = 0; i < 13; ++i) {
            q[1 + i / 2] |= static_cast<unsigned char>((code[i] - '0') << (i % 2 ? 0 : 4));
        }
    }
}

std::vector<TocEntry> table_of_contents(const Plan& plan, const LeadIn& lead_in) {
    std::vector<TocEntry> pointers;
    auto position = [&pointers](const Track& track, unsigned char point) -> TocEntry& {
        auto& entry = pointers.emplace_back();
        entry.q[0] = control(track) | adr_position;
        entry.q[2] = point;
        return entry;
    };
    for (const auto& track : plan.tracks) {
        address(position(track, bcd(track.number)).q.data() + 7, track.index_one);
    }
    position(plan.tracks.front(), point_first).q[7] = bcd(plan.session.first_track);
    position(plan.tracks.back(), point_last).q[7] = bcd(plan.last_track());
    address(position(plan.tracks.back(), point_lead_out).q.data() + 7, plan.lead_out);

    if (!lead_in.leave_open) {
        return pointers;
    }
    bool disc = plan.session.first() && lead_in.writing_power >= 0;
    auto& next = pointers.emplace_back();
    next.running_time = false;
    next.q[0] = adr_mode5;
    next.q[2] = point_next_session;
    // The next session's program area, after this lead-out and its lead-in.
    address(next.q.data() + 3, plan.end() + later_lead_in);
    next.q[6] = disc ? 2 : 1;
    address(next.q.data() + 7, lead_in.last_lead_out);
    if (disc) {
        auto& facts = pointers.emplace_back();
        facts.running_time = false;
        facts.q[0] = adr_mode5;
        facts.q[2] = point_disc;
        facts.q[3] = static_cast<unsigned char>(lead_in.writing_power);
        address(facts.q.data() + 7, lead_in.disc_lead_in);
    }
    return pointers;
}
}  // namespace

std::vector<TextPack> text_packs(const Plan& plan) {
    std::vector<TextPack> packs;
    for (int type : text_types(plan)) {
        std::vector<std::string> values{latin1(album_text(plan, type))};
        for (const auto& track : plan.tracks) {
            values.push_back(latin1(track_text(track, type)));
        }
        add_text(packs, type, values, plan.session.first_track);
    }
    if (packs.empty()) {
        return packs;
    }

    // The size information block: character code, track range, pack counts.
    std::array<unsigned char, 36> size{};
    size[0] = 0;  // ISO-8859-1
    size[1] = static_cast<unsigned char>(plan.session.first_track);
    size[2] = static_cast<unsigned char>(plan.last_track());
    for (const auto& pack : packs) {
        ++size[4 + pack[0] - 0x80];
    }
    size[4 + 15] = 3;
    size[20] = static_cast<unsigned char>(packs.size() + 2);
    // Block zero is English (EBU code 0x09), as EAC's cdrdao TOC declares it
    // with LANGUAGE_MAP { 0: 9 } and libburn does by default on Linux. The
    // language codes of unused blocks remain zero.
    size[28] = 0x09;
    for (std::size_t i = 0; i < 3; ++i) {
        TextPack pack{};
        pack[0] = 0x8f;
        pack[1] = static_cast<unsigned char>(i);
        pack[2] = static_cast<unsigned char>(packs.size());
        std::copy_n(size.begin() + i * 12, 12, pack.begin() + 4);
        crc(pack.data(), 16);
        packs.push_back(pack);
    }
    return packs;
}

RawImage::RawImage(const Plan& plan, const LeadIn& lead_in)
    : plan_(plan), lead_in_(lead_in), pcm_(plan), packs_(text_packs(plan)),
      toc_(table_of_contents(plan, lead_in)) {
    if (lead_in.start >= plan.session.program) {
        throw std::runtime_error("The lead-in must come before the session's tracks");
    }
    if (!plan.session.first() && lead_in.start != plan.session.lead_in()) {
        throw std::runtime_error("A later session's lead-in must end where its tracks begin");
    }
}

std::int64_t RawImage::size() const {
    return (end_sector() - first_sector()) * block_bytes;
}

void RawImage::lead_in_q(std::int64_t sector, std::array<unsigned char, 12>& q) const {
    // Each entry is repeated in three consecutive sectors.
    auto elapsed = sector - lead_in_.start;
    const auto& entry = toc_[static_cast<std::size_t>(elapsed / 3) % toc_.size()];
    q = entry.q;
    if (entry.running_time) {
        msf(q.data() + 3, elapsed);
    }
}

// Position, or a catalog number or ISRC in place of it. Returns whether the
// P channel's pause flag is set.
bool RawImage::program_q(std::int64_t sector, std::array<unsigned char, 12>& q) const {
    const Track* track = &plan_.tracks.back();
    for (const auto& item : plan_.tracks) {
        if (sector < item.end) {
            track = &item;
            break;
        }
    }
    bool lead_out = sector >= plan_.lead_out;
    bool pregap = !lead_out && sector < track->index_one;
    auto relative = lead_out ? sector - plan_.lead_out : std::abs(sector - track->index_one);
    int index = pregap ? 0 : 1;
    if (!pregap && !lead_out) {
        index += static_cast<int>(
            std::upper_bound(track->indices.begin(), track->indices.end(), sector) -
            track->indices.begin());
    }

    q[0] = control(*track) | adr_position;
    q[1] = lead_out ? lead_out_track : bcd(track->number);
    q[2] = bcd(index);
    msf(q.data() + 3, relative);
    address(q.data() + 7, sector);

    // Do not replace a boundary's position record with identification data.
    bool boundary = sector == track->start || sector == track->index_one ||
                    sector == plan_.lead_out ||
                    std::binary_search(track->indices.begin(), track->indices.end(), sector);
    if (!boundary && !lead_out) {
        int slot = static_cast<int>((sector % 90 + 90) % 90);
        bool isrc = slot == 50 && !track->isrc.empty();
        if (isrc || (slot == 0 && !plan_.catalog.empty())) {
            q.fill(0);
            q[0] = control(*track) | (isrc ? adr_isrc : adr_catalog);
            q[9] = bcd((sector + session_pregap) % 75);
            identification(q, isrc ? track->isrc : plan_.catalog, isrc);
        }
    }
    if (lead_out) {
        return relative >= session_pregap && ((relative - session_pregap) % 38 < 19);
    }
    return pregap || sector == track->index_one;
}

// CD-Text: four packs of 18 bytes per sector, as 96 six-bit R-W symbols.
void RawImage::text_subcode(std::int64_t sector, unsigned char* output) const {
    std::array<unsigned char, 72> bytes{};
    for (std::size_t i = 0; i < 4; ++i) {
        auto index = (static_cast<std::size_t>(sector - lead_in_.start) * 4 + i) % packs_.size();
        std::copy(packs_[index].begin(), packs_[index].end(), bytes.begin() + i * 18);
    }
    for (std::size_t i = 0; i < 96; ++i) {
        auto bit = i * 6;
        unsigned pair = static_cast<unsigned>(bytes[bit / 8]) << 8;
        if (bit / 8 + 1 < 72) {
            pair |= bytes[bit / 8 + 1];
        }
        output[i] = (pair >> (10 - bit % 8)) & 63;
    }
}

void RawImage::subchannels(std::int64_t sector, unsigned char* output) const {
    std::array<unsigned char, 12> q{};
    bool pause = false;
    if (sector < plan_.session.program) {
        lead_in_q(sector, q);
        if (!packs_.empty()) {
            text_subcode(sector, output);
        }
    } else {
        pause = program_q(sector, q);
    }
    crc(q.data(), 10);
    for (std::size_t i = 0; i < 96; ++i) {
        output[i] |=
            static_cast<unsigned char>((pause ? 0x80 : 0) | (((q[i / 8] >> (7 - i % 8)) & 1) << 6));
    }
}

void RawImage::read(std::int64_t position, char* output, std::size_t bytes) {
    if (position < 0 || position > size() ||
        bytes > static_cast<std::uint64_t>(size() - position)) {
        throw std::runtime_error("Raw image read is outside the authored disc");
    }
    while (bytes) {
        auto sector = first_sector() + position / block_bytes;
        auto offset = static_cast<std::size_t>(position % block_bytes);
        auto count = std::min<std::size_t>(bytes, block_bytes - offset);
        std::array<unsigned char, block_bytes> block{};
        if (sector >= plan_.session.program && sector < plan_.lead_out) {
            pcm_.read_sectors(sector, 1, reinterpret_cast<char*>(block.data()));
        }
        subchannels(sector, block.data() + sector_bytes);
        std::memcpy(output, block.data() + offset, count);
        output += count;
        position += static_cast<std::int64_t>(count);
        bytes -= count;
    }
}

void RawImage::read_sectors(std::int64_t sector, std::int64_t count, char* output) {
    read((sector - first_sector()) * block_bytes, output,
        static_cast<std::size_t>(count * block_bytes));
}
}  // namespace oac
