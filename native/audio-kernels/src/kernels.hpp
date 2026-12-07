#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <span>
#include <utility>
#include <vector>

namespace oac {

using Bytes = std::span<const unsigned char>;

std::pair<std::uint32_t, std::uint32_t> accuraterip(
    Bytes pcm, std::size_t first, std::size_t count, std::uint64_t weight);
std::pair<std::uint32_t, std::uint32_t> accuraterip_sums(
    Bytes pcm, std::size_t first, std::size_t count);

std::uint32_t pcm_peak(Bytes pcm);
// Silent frame count, peak magnitude, first and last nonzero frame. Positions
// equal the block's frame count when it contains no sound (including empty PCM).
std::array<std::size_t, 4> pcm_silence(Bytes pcm);
std::vector<unsigned char> pcm_gain(Bytes pcm, std::uint32_t numerator, std::uint32_t denominator);
std::pair<std::vector<unsigned char>, std::array<double, 8>> pcm_deemphasis(
    Bytes pcm, std::array<double, 8> state);
std::vector<unsigned char> pcm_fade(Bytes pcm, std::uint64_t first, std::uint64_t frames,
    std::uint64_t fade_in, std::uint64_t fade_out);

std::vector<std::uint16_t> locator(std::span<const std::uint16_t> syndrome);
// Corrections (block, XOR magnitude) explaining a CTDB syndrome difference.
// Erasures are blocks known to be suspect; they cost one equation each. A
// difference the parity cannot explain sets `failure`; invalid input throws.
struct Decoded {
    std::vector<std::pair<std::uint32_t, std::uint16_t>> corrections;
    const char* failure = nullptr;
};
Decoded try_decode(std::span<const std::uint16_t> syndrome, std::uint32_t blocks,
    bool search_offset, std::span<const std::uint32_t> erasures);
// As try_decode, but an unexplained difference throws std::invalid_argument.
std::vector<std::pair<std::uint32_t, std::uint16_t>> decode(std::span<const std::uint16_t> syndrome,
    std::uint32_t blocks, bool search_offset, std::span<const std::uint32_t> erasures);
std::vector<std::uint16_t> shift_syndrome(std::span<const std::uint16_t> values,
    std::uint16_t first, std::uint16_t last, std::span<const std::array<std::uint16_t, 3>> powers,
    bool forward);

class Syndromes {
public:
    Syndromes(std::size_t lanes, std::size_t count);
    void update(Bytes pcm);
    std::vector<std::uint16_t> column(std::size_t lane) const;
    std::size_t lanes() const { return lanes_; }
    std::size_t count() const { return count_; }
    // Every plane, plane-major: values[plane * lanes + lane].
    std::vector<std::uint16_t> snapshot() const;

private:
    std::size_t lanes_;
    std::size_t count_;
    std::vector<std::uint16_t> values_;
    mutable std::mutex mutex_;
};

// One recovery-record column to match: a word lane and its reference syndromes.
struct Probe {
    std::size_t lane;
    std::vector<std::uint16_t> reference;
};

// Disc-relative 16-bit-word intervals [start, end) that may hold damaged audio.
using WordIntervals = std::vector<std::pair<std::int64_t, std::int64_t>>;

// Syndrome columns of a complete CTDB checksum window at any read offset.
//
// The window's syndromes cover whole blocks of `lanes` words. Moving it by an
// offset moves words across its two edges, so the window also keeps the block
// before it, its first and last blocks, and the block after it.
class CTDBWindow {
public:
    CTDBWindow(const Syndromes& syndromes, Bytes before, Bytes first, Bytes last, Bytes after,
        std::span<const std::array<std::uint16_t, 3>> powers);

    // The syndromes of one word lane with the window moved by `offset` frames.
    std::vector<std::uint16_t> column(std::int64_t offset, std::size_t lane) const;

    // The offsets, in the order given, whose differences from the probes the
    // parity explains. Each hint set is tried in turn, as precise hints must not
    // be hidden by broad ones. Away from offset zero an offset also needs an
    // anchor probe that decodes with spare parity, as the reference finder does.
    std::vector<std::int64_t> search(std::span<const std::int64_t> offsets,
        std::span<const Probe> probes, std::span<const WordIntervals> hint_sets,
        std::int64_t start_word, std::uint32_t blocks) const;

    // Word corrections (disc-relative word, XOR value) at one offset, in word
    // order. Throws std::invalid_argument when a probe's difference is unexplained.
    std::vector<std::pair<std::int64_t, std::uint16_t>> corrections(std::int64_t offset,
        std::span<const Probe> probes, const WordIntervals& hints, std::int64_t start_word,
        std::uint32_t blocks) const;

private:
    std::uint16_t word(const std::vector<unsigned char>& block, std::size_t lane) const;
    // Tries the hinted suspects first, then the difference alone.
    Decoded decode_probe(const Probe& probe, std::int64_t offset, const WordIntervals& hints,
        std::int64_t start_word, std::uint32_t blocks, bool search_offset) const;

    std::size_t lanes_;
    std::size_t count_;
    std::vector<std::uint16_t> values_;
    std::vector<unsigned char> before_, first_, last_, after_;
    std::vector<std::array<std::uint16_t, 3>> powers_;
};

// Suspect blocks of one word lane, or none when the hints are too broad to fit.
std::vector<std::uint32_t> hint_positions(const WordIntervals& hints, std::int64_t start_word,
    std::size_t lane, std::size_t lanes, std::uint32_t blocks, std::size_t maximum);

}  // namespace oac
