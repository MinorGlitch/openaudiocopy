#include "kernels.hpp"

#include <algorithm>
#include <bitset>
#include <cstring>
#include <stdexcept>
#include <string_view>
#include <unordered_map>

namespace oac {
namespace {
constexpr std::size_t max_starts = 129;
using Starts = std::bitset<max_starts>;
struct Occurrences {
    Starts left;
    Starts right;
    std::size_t last_left = 0;
    std::size_t last_right = 0;
};
using KeyIndex = std::unordered_map<std::string_view, Occurrences>;

KeyIndex index_fragments(
    Bytes left, Bytes left_flags, Bytes right, Bytes right_flags, std::size_t words) {
    if (words == 0 || words > 32) {
        throw std::invalid_argument("Invalid fragment length");
    }
    KeyIndex keys;
    auto index = [&](Bytes pcm, Bytes flags, bool first) {
        if (flags.size() > max_starts - 1 + words || pcm.size() != flags.size() * 2) {
            throw std::invalid_argument("Invalid fragment search window");
        }
        std::size_t clean = 0;
        for (std::size_t i = 0; i < flags.size(); ++i) {
            clean = flags[i] ? 0 : clean + 1;
            if (clean < words) continue;
            const auto start = i + 1 - words;
            const std::string_view key(
                reinterpret_cast<const char*>(pcm.data() + 2 * start), 2 * words);
            if (first) {
                auto& entry = keys[key];
                entry.left.set(start);
                entry.last_left = start;
            } else if (const auto found = keys.find(key); found != keys.end()) {
                found->second.right.set(start);
                found->second.last_right = start;
            }
        }
    };
    index(left, left_flags, true);
    index(right, right_flags, false);

    return keys;
}
}  // namespace

// A missing result means no shifted fragment exists, so longer keys cannot
// reveal one. False means at least one shifted fragment was inconclusive.
std::optional<bool> competing_fragment(
    Bytes left, Bytes left_flags, Bytes right, Bytes right_flags, std::size_t words) {
    const auto keys = index_fragments(left, left_flags, right, right_flags, words);
    bool shifted = false;
    for (const auto& entry : keys) {
        const auto& p = entry.second;
        if (p.right.none()) continue;
        const auto nl = p.left.count();
        const auto nr = p.right.count();
        if (nl == 1 && nr == 1 && p.last_left == p.last_right) continue;
        shifted = true;

        // The synchronization graph for one key is a complete bipartite
        // graph, except for the excluded pair (0, 0). A shifted pair can
        // have exactly one partner at both ends only in these three cases.
        const bool unique = nl == 1 && nr == 1;
        const bool shared_zero = p.left[0] && p.right[0];
        const bool single_nonzero_pair = shared_zero &&
            ((nl == 2 && nr == 1) || (nl == 1 && nr == 2));
        if (!unique && !single_nonzero_pair) continue;
        const auto source = p.last_left;
        if (source + words > right_flags.size()) continue;
        for (auto i = source; i < source + words; ++i) {
            if (!right_flags[i] &&
                (left[2 * i] != right[2 * i] || left[2 * i + 1] != right[2 * i + 1])) {
                return true;
            }
        }
    }
    if (!shifted) return std::nullopt;
    return false;
}

std::size_t matching_word_prefix(
    Bytes left, Bytes right, std::size_t left_word, std::size_t right_word,
    std::size_t max_words) {
    if (left_word > left.size() / 2 || right_word > right.size() / 2) {
        throw std::invalid_argument("PCM word offset exceeds input length");
    }
    const auto count = std::min({max_words, left.size() / 2 - left_word,
                                 right.size() / 2 - right_word});
    if (count == 0) return 0;

    const auto a = left.subspan(left_word * 2, count * 2);
    const auto b = right.subspan(right_word * 2, count * 2);
    if (std::memcmp(a.data(), b.data(), a.size()) == 0) return count;
    const auto different = std::mismatch(a.begin(), a.end(), b.begin()).first;
    return static_cast<std::size_t>(different - a.begin()) / 2;
}

// Compare every clean occurrence of each common key within two bounded
// search windows. String equality checks every PCM byte even on a hash clash.
std::optional<std::vector<std::size_t>> fragment_occurrences(
    Bytes left, Bytes left_flags, Bytes right, Bytes right_flags, std::size_t words) {
    const auto keys = index_fragments(left, left_flags, right, right_flags, words);
    std::vector<std::size_t> matches;
    for (const auto& entry : keys) {
        const auto& positions = entry.second;
        if (positions.right.none()) continue;
        if (positions.left != positions.right) return std::nullopt;
        // The (0,0) pair is excluded from the synchronization search.
        if (positions.last_left != 0 && positions.left.count() == 1) {
            matches.push_back(positions.last_left);
        }
    }
    std::sort(matches.begin(), matches.end());
    return matches;
}
}  // namespace oac
