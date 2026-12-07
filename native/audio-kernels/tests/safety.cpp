#include "kernels.hpp"

#include <array>
#include <cstdio>
#include <exception>
#include <limits>
#include <stdexcept>
#include <vector>

namespace {

void require(bool condition) {
    if (!condition) {
        throw std::runtime_error("Native kernel conformance failure");
    }
}

template <typename Function>
void invalid(Function operation) {
    try {
        operation();
    } catch (const std::invalid_argument&) {
        return;
    }
    throw std::runtime_error("Invalid bounds were accepted");
}

void field_words() {
    // Each field element is multiplied by each root. The reference performs
    // polynomial reduction directly, independently of the production tables.
    for (unsigned start = 0; start < 65536; start += 512) {
        oac::Syndromes state(512, 16);
        std::vector<unsigned char> bytes(1024);
        for (std::size_t lane = 0; lane < 512; ++lane) {
            const auto word = start + lane;
            bytes[2 * lane] = static_cast<unsigned char>(word);
            bytes[2 * lane + 1] = static_cast<unsigned char>(word >> 8);
        }
        state.update(bytes);
        state.update(std::vector<unsigned char>(1024));
        for (unsigned lane = 0; lane < 512; ++lane) {
            auto word = start + lane;
            const auto actual = state.column(lane);
            for (unsigned index = 0; index < 16; ++index) {
                require(actual[index] == word);
                word <<= 1;
                if ((word & 0x10000) != 0) {
                    word ^= 0x1100b;
                }
            }
        }
    }
}

void arithmetic_and_bounds() {
    const std::array<unsigned char, 4> extremes{0, 128, 255, 127};
    require(oac::pcm_gain(extremes, 2, 1) ==
            std::vector<unsigned char>(extremes.begin(), extremes.end()));
    require(oac::pcm_gain(extremes, 0, 1) == std::vector<unsigned char>(4));
    invalid([&] { oac::pcm_gain(extremes, 1, 0); });
    invalid([&] { oac::pcm_fade(extremes, 1, 1, 1, 1); });
    require(oac::pcm_fade(extremes, 0, 1, 1, 0) == std::vector<unsigned char>(4));
    const auto maximum = std::numeric_limits<std::uint64_t>::max();
    require(oac::pcm_fade(extremes, maximum - 1, maximum, maximum, maximum) ==
            std::vector<unsigned char>(4));
    for (std::uint64_t position = maximum - 200; position < maximum; ++position) {
        require(oac::pcm_fade(extremes, position, maximum, maximum, 0).size() == 4);
    }
    require(oac::pcm_peak({}) == 0);
    require(oac::pcm_silence({}) == std::array<std::size_t, 4>{0, 0, 0, 0});
    require(oac::pcm_silence(extremes) == std::array<std::size_t, 4>{0, 32768, 0, 0});
    invalid([] { oac::pcm_silence(std::array<unsigned char, 3>{}); });
    invalid([] { oac::pcm_peak(std::array<unsigned char, 3>{}); });
    for (unsigned word = 0; word < 65536; ++word) {
        const std::array<unsigned char, 4> pcm{
            0, 0, static_cast<unsigned char>(word), static_cast<unsigned char>(word >> 8)};
        require(oac::pcm_peak(pcm) == (word < 32768 ? word : 65536 - word));
    }
    const std::array<unsigned char, 8> ones{255, 255, 255, 255, 255, 255, 255, 255};
    require(oac::accuraterip(ones, 0, 1, 2) ==
            std::pair<std::uint32_t, std::uint32_t>{0xfffffffe, 0xffffffff});
    require(oac::accuraterip(ones, 0, 2, 0x7ffffffe) ==
            std::pair<std::uint32_t, std::uint32_t>{3, 0xfffffffe});
    invalid([&] { oac::accuraterip(ones, 0, 3, 1); });
    invalid([&] { oac::accuraterip(ones, std::numeric_limits<std::size_t>::max(), 1, 1); });
    invalid([&] { oac::accuraterip(ones, 0, 2, 0x7fffffff); });
    invalid([&] { oac::accuraterip(ones, 0, 1, 0); });
    invalid([] { const oac::Syndromes state(0, 16); });
    invalid([] { const oac::Syndromes state(11760, 17); });
    oac::Syndromes state(11760, 16);
    state.update(std::vector<unsigned char>(23520, 255));
    invalid([&] { state.update(ones); });
    invalid([&] { state.column(11760); });
    invalid([] { oac::locator(std::vector<std::uint16_t>(17)); });
    require(oac::locator(std::vector<std::uint16_t>(16)) == std::vector<std::uint16_t>{1});
    const std::vector<std::uint16_t> single_error(16, 0x1234);
    require(oac::locator(single_error) == std::vector<std::uint16_t>({1, 1}));
    std::uint32_t random = 314159;
    for (unsigned size = 1; size <= 16; ++size) {
        for (unsigned trial = 0; trial < 1000; ++trial) {
            std::vector<std::uint16_t> words(size);
            for (auto& word : words) {
                random = random * 1664525U + 1013904223U;
                word = static_cast<std::uint16_t>(random >> 16);
            }
            require(!oac::locator(words).empty());
        }
    }
    const std::array<std::uint16_t, 1> value{0x8000};
    const std::array<std::array<std::uint16_t, 3>, 1> factors{{{2, 1, 1}}};
    require(oac::shift_syndrome(value, 0, 0, factors, true)[0] == 0x100b);
    invalid([&] { oac::shift_syndrome(value, 0, 0, {}, true); });
    field_words();
}

}  // namespace

int main() {
    try {
        arithmetic_and_bounds();
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
    return 0;
}
