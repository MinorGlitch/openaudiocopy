#include "kernels.hpp"

#include <stdexcept>

namespace oac {

std::pair<std::uint32_t, std::uint32_t> accuraterip_sums(
    Bytes pcm, std::size_t first, std::size_t count) {
    const auto frames = pcm.size() / 4;
    if (pcm.size() % 4 != 0 || first > frames || count > frames - first ||
        count > 0x7fffffff) {
        throw std::invalid_argument("Invalid AccurateRip sum geometry");
    }
    std::uint32_t sum = 0;
    std::uint32_t weighted = 0;
    for (std::size_t index = 0; index < count; ++index) {
        const auto* word = pcm.data() + (first + index) * 4;
        const auto value = std::uint32_t(word[0]) | (std::uint32_t(word[1]) << 8) |
                           (std::uint32_t(word[2]) << 16) | (std::uint32_t(word[3]) << 24);
        sum += value;
        weighted += static_cast<std::uint32_t>((std::uint64_t(index) + 1) * value);
    }
    return {sum, weighted};
}

std::pair<std::uint32_t, std::uint32_t> accuraterip(
    Bytes pcm, std::size_t first, std::size_t count, std::uint64_t weight) {
    const auto frames = pcm.size() / 4;
    if (pcm.size() % 4 != 0 || first > frames || count > frames - first ||
        weight == 0 || weight > 0x7fffffff || count > 0x80000000ULL - weight) {
        throw std::invalid_argument("Invalid AccurateRip block geometry");
    }

    std::uint32_t low = 0;
    std::uint32_t folded = 0;
    for (std::size_t index = 0; index < count; ++index) {
        const auto* word = pcm.data() + (first + index) * 4;
        // Decode explicitly: neither host endianness nor pointer alignment is assumed.
        const auto value = std::uint32_t(word[0]) | (std::uint32_t(word[1]) << 8) |
                           (std::uint32_t(word[2]) << 16) | (std::uint32_t(word[3]) << 24);
        const auto product = (weight + index) * value;
        low += static_cast<std::uint32_t>(product);
        folded += static_cast<std::uint32_t>(product) +
                  static_cast<std::uint32_t>(product >> 32);
    }
    return {low, folded};
}

}  // namespace oac
