#pragma once
#include "writer.hpp"
#include <array>

namespace oac {
using TextPack = std::array<unsigned char, 18>;
std::vector<TextPack> text_packs(const Plan& plan);

// What a session's lead-in says beyond its own tracks.
struct LeadIn {
    // The first sector of this session's lead-in.
    std::int64_t start;
    // Mode-5 pointers that leave the disc open for another session (B0), and
    // in the first session also the disc's recording facts from the ATIP (C0).
    bool leave_open = false;
    // The latest possible start of the outermost lead-out, from the ATIP.
    std::int64_t last_lead_out = 0;
    // The disc's first lead-in and the ATIP's indicative writing power; a
    // negative power leaves the C0 pointer out.
    std::int64_t disc_lead_in = 0;
    int writing_power = -1;
};

// One lead-in TOC entry. Position entries carry the lead-in's running time in
// bytes 3-5; mode-5 entries use those bytes for their own values.
struct TocEntry {
    std::array<unsigned char, 12> q{};
    bool running_time = true;
};

// IMAPI's default raw image origin: MSF 95:00:00.
constexpr std::int64_t imapi_lead_in = -22650;

// DAO-96: each sector is 2352 little-endian PCM bytes followed by 96 bytes of
// interleaved P-W subchannel. The image runs from the lead-in to the end of
// the session's lead-out.
class RawImage {
    Plan plan_;
    LeadIn lead_in_;
    PcmFile pcm_;
    std::vector<TextPack> packs_;
    std::vector<TocEntry> toc_;
    void lead_in_q(std::int64_t sector, std::array<unsigned char, 12>& q) const;
    bool program_q(std::int64_t sector, std::array<unsigned char, 12>& q) const;
    void text_subcode(std::int64_t sector, unsigned char* output) const;
    void subchannels(std::int64_t sector, unsigned char* output) const;

public:
    static constexpr int block_bytes = 2448;
    RawImage(const Plan& plan, const LeadIn& lead_in);
    std::int64_t first_sector() const { return lead_in_.start; }
    std::int64_t end_sector() const { return plan_.end(); }
    std::int64_t size() const;
    void read(std::int64_t position, char* output, std::size_t bytes);
    // Whole sectors from a disc address.
    void read_sectors(std::int64_t sector, std::int64_t count, char* output);
};
}  // namespace oac
