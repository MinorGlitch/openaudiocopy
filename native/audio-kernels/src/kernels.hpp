#pragma once

#include <cstddef>
#include <array>
#include <cstdint>
#include <mutex>
#include <optional>
#include <span>
#include <utility>
#include <vector>

namespace oac {

using Bytes = std::span<const unsigned char>;

std::pair<std::uint32_t, std::uint32_t> accuraterip(
    Bytes pcm, std::size_t first, std::size_t count, std::uint64_t weight);
std::pair<std::uint32_t, std::uint32_t> accuraterip_sums(
    Bytes pcm, std::size_t first, std::size_t count);

std::size_t matching_word_prefix(
    Bytes left, Bytes right, std::size_t left_word, std::size_t right_word,
    std::size_t max_words);

std::optional<bool> competing_fragment(
    Bytes left, Bytes left_flags, Bytes right, Bytes right_flags, std::size_t words);

std::optional<std::vector<std::size_t>> fragment_occurrences(
    Bytes left, Bytes left_flags, Bytes right, Bytes right_flags, std::size_t words);

std::uint32_t pcm_peak(Bytes pcm);
// Silent frame count, peak magnitude, first and last nonzero frame. Positions
// equal the block's frame count when it contains no sound (including empty PCM).
std::array<std::size_t, 4> pcm_silence(Bytes pcm);
std::vector<unsigned char> pcm_gain(Bytes pcm, std::uint32_t numerator, std::uint32_t denominator);
std::pair<std::vector<unsigned char>, std::array<double, 8>> pcm_deemphasis(
    Bytes pcm, std::array<double, 8> state);
std::vector<unsigned char> pcm_fade(
    Bytes pcm, std::uint64_t first, std::uint64_t frames,
    std::uint64_t fade_in, std::uint64_t fade_out);

std::vector<std::uint16_t> locator(std::span<const std::uint16_t> syndrome);
std::vector<std::uint16_t> shift_syndrome(
    std::span<const std::uint16_t> values, std::uint16_t first, std::uint16_t last,
    std::span<const std::array<std::uint16_t, 3>> powers, bool forward);

class Syndromes {
public:
    Syndromes(std::size_t lanes, std::size_t count);
    void update(Bytes pcm);
    std::vector<std::uint16_t> column(std::size_t lane) const;

private:
    std::size_t lanes_;
    std::size_t count_;
    std::vector<std::uint16_t> values_;
    mutable std::mutex mutex_;
};

}  // namespace oac
