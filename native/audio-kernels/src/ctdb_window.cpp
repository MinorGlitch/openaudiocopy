#include "kernels.hpp"

#include "samples.hpp"

#include <algorithm>
#include <stdexcept>

namespace oac {
namespace {

// Rounds toward positive infinity for either sign of `value`.
std::int64_t ceil_divide(std::int64_t value, std::int64_t divisor) {
    if (value >= 0) {
        return (value + divisor - 1) / divisor;
    }
    return -((-value) / divisor);
}

std::vector<unsigned char> edge_block(Bytes block, std::size_t lanes) {
    if (block.size() != lanes * 2) {
        throw std::invalid_argument("CTDB window edges require one complete block each");
    }
    return {block.begin(), block.end()};
}

}  // namespace

std::vector<std::uint32_t> hint_positions(const WordIntervals& hints, std::int64_t start_word,
    std::size_t lane, std::size_t lanes, std::uint32_t blocks, std::size_t maximum) {
    if (lanes == 0) {
        throw std::invalid_argument("CTDB hint positions need at least one word lane");
    }
    const auto origin = start_word + static_cast<std::int64_t>(lane);
    const auto stride = static_cast<std::int64_t>(lanes);
    std::vector<std::uint32_t> positions;
    for (const auto& [start, end] : hints) {
        const auto first = std::max<std::int64_t>(0, ceil_divide(start - origin, stride));
        const auto stop = std::min<std::int64_t>(blocks, ceil_divide(end - origin, stride));
        if (stop <= first) {
            continue;
        }
        if (positions.size() + static_cast<std::size_t>(stop - first) > maximum) {
            // Broad or compacted histories are not precise enough for this
            // column. Never truncate them into an apparently useful subset.
            return {};
        }
        for (auto block = first; block < stop; ++block) {
            positions.push_back(static_cast<std::uint32_t>(block));
        }
    }
    return positions;
}

CTDBWindow::CTDBWindow(const Syndromes& syndromes, Bytes before, Bytes first, Bytes last,
    Bytes after, std::span<const std::array<std::uint16_t, 3>> powers)
    : lanes_(syndromes.lanes()), count_(syndromes.count()), values_(syndromes.snapshot()),
      before_(edge_block(before, lanes_)), first_(edge_block(first, lanes_)),
      last_(edge_block(last, lanes_)), after_(edge_block(after, lanes_)),
      powers_(powers.begin(), powers.end()) {
    if (powers_.size() != count_) {
        throw std::invalid_argument("CTDB window powers must match its syndrome count");
    }
}

std::uint16_t CTDBWindow::word(const std::vector<unsigned char>& block, std::size_t lane) const {
    return word_at(block.data() + lane * 2);
}

std::vector<std::uint16_t> CTDBWindow::column(std::int64_t offset, std::size_t lane) const {
    const auto stride = static_cast<std::int64_t>(lanes_);
    if (lane >= lanes_ || offset <= -stride / 2 || offset >= stride / 2) {
        throw std::invalid_argument("Invalid CTDB word lane or offset");
    }
    // Each frame is two words, so an offset moves a lane by twice as many words.
    const auto moved = static_cast<std::int64_t>(lane) + offset * 2;
    const auto shift = moved < 0 ? -1 : (moved >= stride ? 1 : 0);
    const auto source = static_cast<std::size_t>(moved - shift * stride);

    std::vector<std::uint16_t> values(count_);
    for (std::size_t index = 0; index < count_; ++index) {
        values[index] = values_[index * lanes_ + source];
    }
    if (shift == 0) {
        return values;
    }
    // A later window drops the source lane's first word and gains the word
    // after the window; an earlier one gains the word before and drops the last.
    if (shift > 0) {
        return shift_syndrome(values, word(first_, source), word(after_, source), powers_, true);
    }
    return shift_syndrome(values, word(before_, source), word(last_, source), powers_, false);
}

Decoded CTDBWindow::decode_probe(const Probe& probe, std::int64_t offset,
    const WordIntervals& hints, std::int64_t start_word, std::uint32_t blocks,
    bool search_offset) const {
    if (probe.reference.size() > count_) {
        throw std::invalid_argument("CTDB probe has more syndromes than the window");
    }
    const auto observed = column(offset, probe.lane);
    std::vector<std::uint16_t> difference(probe.reference.size());
    bool damaged = false;
    for (std::size_t index = 0; index < difference.size(); ++index) {
        difference[index] = static_cast<std::uint16_t>(observed[index] ^ probe.reference[index]);
        damaged = damaged || difference[index] != 0;
    }
    if (damaged) {
        const auto suspects =
            hint_positions(hints, start_word, probe.lane, lanes_, blocks, difference.size());
        if (!suspects.empty()) {
            auto decoded = try_decode(difference, blocks, search_offset, suspects);
            if (decoded.failure == nullptr) {
                return decoded;
            }
        }
    }
    return try_decode(difference, blocks, search_offset, {});
}

std::vector<std::int64_t> CTDBWindow::search(std::span<const std::int64_t> offsets,
    std::span<const Probe> probes, std::span<const WordIntervals> hint_sets,
    std::int64_t start_word, std::uint32_t blocks) const {
    const auto anchor = [](const Probe& probe) {
        return std::any_of(
            probe.reference.begin(), probe.reference.end(), [](auto value) { return value != 0; });
    };

    std::vector<std::int64_t> accepted;
    for (const auto offset : offsets) {
        const auto origin = start_word + offset * 2;
        const auto explained = [&](const Probe& probe, const WordIntervals& hints,
                                   bool search_offset) {
            return decode_probe(probe, offset, hints, origin, blocks, search_offset).failure ==
                   nullptr;
        };
        for (const auto& hints : hint_sets) {
            if (offset != 0) {
                const auto anchored =
                    std::any_of(probes.begin(), probes.end(), [&](const auto& probe) {
                        return anchor(probe) && explained(probe, hints, true);
                    });
                if (!anchored) {
                    continue;
                }
            }
            const auto consistent = std::all_of(probes.begin(), probes.end(),
                [&](const auto& probe) { return explained(probe, hints, false); });
            if (consistent) {
                accepted.push_back(offset);
                break;
            }
        }
    }
    return accepted;
}

std::vector<std::pair<std::int64_t, std::uint16_t>> CTDBWindow::corrections(std::int64_t offset,
    std::span<const Probe> probes, const WordIntervals& hints, std::int64_t start_word,
    std::uint32_t blocks) const {
    const auto origin = start_word + offset * 2;
    std::vector<std::pair<std::int64_t, std::uint16_t>> result;
    for (const auto& probe : probes) {
        const auto decoded = decode_probe(probe, offset, hints, origin, blocks, false);
        if (decoded.failure != nullptr) {
            throw std::invalid_argument(decoded.failure);
        }
        for (const auto& [block, value] : decoded.corrections) {
            const auto word = origin +
                              static_cast<std::int64_t>(block) * static_cast<std::int64_t>(lanes_) +
                              static_cast<std::int64_t>(probe.lane);
            result.emplace_back(word, value);
        }
    }
    std::sort(result.begin(), result.end());
    return result;
}

}  // namespace oac
