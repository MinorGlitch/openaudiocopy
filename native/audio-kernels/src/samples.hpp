#pragma once

// CD audio stores each sample as a little-endian signed 16-bit word. Every
// kernel reads samples through these two functions.

#include <cstdint>

namespace oac {

// The unsigned word whose low byte is `bytes[0]`. Accepts char or unsigned char.
template <typename Byte>
std::uint16_t word_at(const Byte* bytes) {
    const auto low = static_cast<unsigned>(static_cast<unsigned char>(bytes[0]));
    const auto high = static_cast<unsigned>(static_cast<unsigned char>(bytes[1]));
    return static_cast<std::uint16_t>(low | (high << 8U));
}

// The same word as a signed sample, -32768 to 32767.
template <typename Byte>
std::int32_t sample_at(const Byte* bytes) {
    const std::int32_t word = word_at(bytes);
    return word < 0x8000 ? word : word - 0x10000;
}

}  // namespace oac
