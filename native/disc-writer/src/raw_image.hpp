#pragma once
#include "writer.hpp"
#include <array>

namespace oac {
using TextPack = std::array<unsigned char, 18>;
std::vector<TextPack> text_packs(const Plan& plan);

// DAO-96: 2352 little-endian PCM bytes followed by 96 interleaved P-W bytes.
// The default IMAPI image origin is MSF 95:00:00, or LBA -22650.
class RawImage {
    Plan plan_;
    PcmFile pcm_;
    std::vector<TextPack> packs_;
    void subchannels(std::int64_t sector, unsigned char* output) const;
public:
    static constexpr std::int64_t first_sector = -22650;
    static constexpr int block_bytes = 2448;
    explicit RawImage(const Plan& plan);
    std::int64_t size() const;
    void read(std::int64_t position, char* output, std::size_t bytes);
};
} // namespace oac
