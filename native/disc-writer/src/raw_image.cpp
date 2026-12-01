#include "raw_image.hpp"
#include <algorithm>
#include <cstring>

namespace oac {
namespace {
unsigned char bcd(std::int64_t number) {
    if (number < 0 || number > 99) throw std::runtime_error("CD time exceeds the address range");
    return static_cast<unsigned char>((number / 10) * 16 + number % 10);
}
void msf(unsigned char* destination, std::int64_t sectors) {
    destination[0] = bcd(sectors / 4500);
    destination[1] = bcd(sectors / 75 % 60);
    destination[2] = bcd(sectors % 75);
}
void crc(unsigned char* data, std::size_t length) {
    std::uint16_t value = 0;
    for (std::size_t i = 0; i < length; ++i) {
        value ^= static_cast<std::uint16_t>(data[i]) << 8;
        for (int bit = 0; bit < 8; ++bit)
            value = static_cast<std::uint16_t>((value << 1) ^ ((value & 0x8000) ? 0x1021 : 0));
    }
    value = static_cast<std::uint16_t>(~value);
    data[length] = value >> 8;
    data[length + 1] = value & 255;
}
unsigned char control(const Track& track) {
    return static_cast<unsigned char>((track.copy ? 0x20 : 0) | (track.emphasis ? 0x10 : 0));
}

void add_text(std::vector<TextPack>& packs, int type, const std::vector<std::string>& values) {
    std::size_t track = 0, position = 0;
    while (track < values.size()) {
        TextPack pack{};
        pack[0] = static_cast<unsigned char>(type);
        pack[1] = static_cast<unsigned char>(track);
        pack[2] = static_cast<unsigned char>(packs.size());
        pack[3] = static_cast<unsigned char>(std::min<std::size_t>(position, 15));
        for (int i = 4; i < 16 && track < values.size(); ++i) {
            if (position == values[track].size()) { ++track; position = 0; }
            else pack[i] = static_cast<unsigned char>(values[track][position++]);
        }
        if (packs.size() >= 253) throw std::runtime_error("The project's CD-Text is too large for a CD");
        crc(pack.data(), 16);
        packs.push_back(pack);
    }
}

void identification(std::array<unsigned char, 12>& q, const std::string& code, bool isrc) {
    if (isrc) {
        // Five six-bit letters/digits, two reserved bits, then seven BCD digits.
        std::uint32_t prefix = 0;
        for (int i = 0; i < 5; ++i) {
            auto c = code[i];
            prefix = (prefix << 6) | static_cast<unsigned>(c >= 'A' ? c - 'A' + 17 : c - '0');
        }
        prefix <<= 2;
        for (int i = 0; i < 4; ++i) q[1 + i] = (prefix >> (24 - 8 * i)) & 255;
        for (int i = 0; i < 7; ++i) q[5 + i / 2] |= (code[5 + i] - '0') << (i % 2 ? 0 : 4);
    } else {
        for (int i = 0; i < 13; ++i) q[1 + i / 2] |= (code[i] - '0') << (i % 2 ? 0 : 4);
    }
}
} // namespace

std::vector<TextPack> text_packs(const Plan& plan) {
    std::vector<TextPack> packs;
    if (!plan.has_text()) return packs;
    for (int type : {0x80, 0x81, 0x83, 0x8e}) {
        auto select = [type](const auto& item) -> std::string {
            if (type == 0x80) return item.title;
            if (type == 0x81) return item.performer;
            return item.composer;
        };
        std::vector<std::string> values{latin1(type == 0x8e ? plan.catalog : select(plan))};
        for (const auto& track : plan.tracks)
            values.push_back(latin1(type == 0x8e ? track.isrc : select(track)));
        if (std::any_of(values.begin(), values.end(), [](const auto& s) { return !s.empty(); }))
            add_text(packs, type, values);
    }
    std::array<unsigned char, 36> size{};
    size[0] = 0; // ISO-8859-1
    size[1] = 1;
    size[2] = static_cast<unsigned char>(plan.tracks.size());
    for (const auto& pack : packs) ++size[4 + pack[0] - 0x80];
    size[4 + 15] = 3;
    size[20] = static_cast<unsigned char>(packs.size() + 2);
    // Block zero is English (EBU code 0x09), as EAC's cdrdao TOC declares it
    // with LANGUAGE_MAP { 0: 9 } and libburn does by default on Linux. The
    // language codes of unused blocks remain zero.
    size[28] = 0x09;
    for (int i = 0; i < 3; ++i) {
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

RawImage::RawImage(const Plan& plan) : plan_(plan), pcm_(plan), packs_(text_packs(plan)) {
    if (plan.lead_out + 6750 + 150 > 100 * 60 * 75)
        throw std::runtime_error("The disc's lead-out exceeds the CD address range");
}

std::int64_t RawImage::size() const {
    return (plan_.lead_out + 6750 - first_sector) * block_bytes;
}

void RawImage::subchannels(std::int64_t sector, unsigned char* output) const {
    std::array<unsigned char, 12> q{};
    bool pause = false;
    const Track* track = &plan_.tracks.back();
    if (sector < -150) {
        auto point = ((sector - first_sector) / 3) % (plan_.tracks.size() + 3);
        q[0] = control(plan_.tracks.front()) | 1;
        msf(q.data() + 3, sector - first_sector);
        if (point < plan_.tracks.size()) {
            const auto& entry = plan_.tracks[point];
            q[0] = control(entry) | 1;
            q[2] = bcd(entry.number);
            msf(q.data() + 7, entry.index_one + 150);
        } else if (point == plan_.tracks.size()) {
            q[2] = 0xa0; q[7] = 1;
        } else if (point == plan_.tracks.size() + 1) {
            q[0] = control(*track) | 1;
            q[2] = 0xa1; q[7] = bcd(plan_.tracks.size());
        } else {
            q[0] = control(*track) | 1;
            q[2] = 0xa2;
            msf(q.data() + 7, plan_.lead_out + 150);
        }
        if (!packs_.empty()) {
            std::array<unsigned char, 72> bytes{};
            for (std::size_t i = 0; i < 4; ++i) {
                auto index = (static_cast<std::size_t>(sector - first_sector) * 4 + i) % packs_.size();
                std::copy(packs_[index].begin(), packs_[index].end(), bytes.begin() + i * 18);
            }
            for (int i = 0; i < 96; ++i) {
                auto bit = i * 6;
                unsigned pair = static_cast<unsigned>(bytes[bit / 8]) << 8;
                if (bit / 8 + 1 < 72) pair |= bytes[bit / 8 + 1];
                output[i] = (pair >> (10 - bit % 8)) & 63;
            }
        }
    } else {
        for (const auto& item : plan_.tracks) if (sector < item.end) { track = &item; break; }
        bool lead_out = sector >= plan_.lead_out;
        bool pregap = !lead_out && sector < track->index_one;
        auto relative = lead_out ? sector - plan_.lead_out : std::abs(sector - track->index_one);
        int index = pregap ? 0 : 1;
        if (!pregap && !lead_out)
            index += std::upper_bound(track->indices.begin(), track->indices.end(), sector) - track->indices.begin();
        q[0] = control(*track) | 1;
        q[1] = lead_out ? 0xaa : bcd(track->number);
        q[2] = bcd(index);
        msf(q.data() + 3, relative);
        msf(q.data() + 7, sector + 150);
        pause = pregap || (!lead_out && sector == track->index_one);
        if (lead_out) pause = relative >= 150 && ((relative - 150) % 38 < 19);
        // Do not replace a boundary's position record with identification data.
        bool boundary = sector == track->start || sector == track->index_one ||
            sector == plan_.lead_out || std::binary_search(track->indices.begin(), track->indices.end(), sector);
        if (!boundary && !lead_out) {
            int slot = static_cast<int>((sector % 90 + 90) % 90);
            bool isrc = slot == 50 && !track->isrc.empty();
            if (isrc || (slot == 0 && !plan_.catalog.empty())) {
                q.fill(0);
                q[0] = control(*track) | (isrc ? 3 : 2);
                q[9] = bcd((sector + 150) % 75);
                identification(q, isrc ? track->isrc : plan_.catalog, isrc);
            }
        }
    }
    crc(q.data(), 10);
    for (int i = 0; i < 96; ++i)
        output[i] |= static_cast<unsigned char>((pause ? 0x80 : 0) | (((q[i / 8] >> (7 - i % 8)) & 1) << 6));
}

void RawImage::read(std::int64_t position, char* output, std::size_t bytes) {
    if (position < 0 || position > size() || bytes > static_cast<std::uint64_t>(size() - position))
        throw std::runtime_error("Raw image read is outside the authored disc");
    while (bytes) {
        auto sector = first_sector + position / block_bytes;
        auto offset = static_cast<int>(position % block_bytes);
        auto count = std::min<std::size_t>(bytes, block_bytes - offset);
        std::array<unsigned char, block_bytes> block{};
        if (sector >= -150 && sector < plan_.lead_out)
            pcm_.read((sector + 150) * 2352, reinterpret_cast<char*>(block.data()), 2352);
        subchannels(sector, block.data() + 2352);
        std::memcpy(output, block.data() + offset, count);
        output += count; position += count; bytes -= count;
    }
}
} // namespace oac
