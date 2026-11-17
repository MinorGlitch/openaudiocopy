#include "kernels.hpp"

#include <stdexcept>
#include <algorithm>
#include <limits>
#include <cmath>

namespace oac {
namespace {

std::int32_t signed_word(Bytes pcm, std::size_t index) {
    const auto word = std::int32_t(pcm[index]) | (std::int32_t(pcm[index + 1]) << 8);
    return word < 0x8000 ? word : word - 0x10000;
}

void put_word(std::vector<unsigned char>& pcm, std::size_t index, std::int64_t value) {
    const auto word = static_cast<std::uint16_t>(value);
    pcm[index] = static_cast<unsigned char>(word & 0xff);
    pcm[index + 1] = static_cast<unsigned char>(word >> 8);
}

// Exact attenuation, including durations whose product with a sample exceeds
// 64 bits. The ordinary CD-sized path needs just one multiply and divide.
std::int32_t attenuate(std::int32_t value, std::uint64_t numerator, std::uint64_t denominator) {
    const auto magnitude = static_cast<std::uint64_t>(value < 0 ? -value : value);
    std::uint64_t scaled = 0;
    if (numerator <= std::numeric_limits<std::uint64_t>::max() / 32768) {
        scaled = magnitude * numerator / denominator;
    } else {
        std::uint64_t remainder = 0;
        for (int bit = 15; bit >= 0; --bit) {
            scaled *= 2;
            if (remainder >= denominator - remainder) {
                remainder -= denominator - remainder;
                ++scaled;
            } else {
                remainder *= 2;
            }
            if ((magnitude & (std::uint64_t{1} << bit)) != 0) {
                if (remainder >= denominator - numerator) {
                    remainder -= denominator - numerator;
                    ++scaled;
                } else {
                    remainder += numerator;
                }
            }
        }
    }
    const auto result = static_cast<std::int32_t>(scaled);
    return value < 0 ? -result : result;
}

}  // namespace

std::uint32_t pcm_peak(Bytes pcm) {
    if (pcm.size() % 4 != 0) {
        throw std::invalid_argument("PCM must contain complete stereo frames");
    }
    std::uint32_t peak = 0;
    for (std::size_t index = 0; index < pcm.size(); index += 2) {
        const auto word = std::uint32_t(pcm[index]) | (std::uint32_t(pcm[index + 1]) << 8);
        // Unsigned magnitude also represents abs(-32768) without signed overflow.
        const auto magnitude = word < 0x8000 ? word : 0x10000U - word;
        if (magnitude > peak) {
            peak = magnitude;
        }
    }
    return peak;
}

std::array<std::size_t, 4> pcm_silence(Bytes pcm) {
    if (pcm.size() % 4 != 0) {
        throw std::invalid_argument("PCM must contain complete stereo frames");
    }
    const auto frames = pcm.size() / 4;
    std::array<std::size_t, 4> result{0, 0, frames, frames};
    for (std::size_t frame = 0; frame < frames; ++frame) {
        const auto left = signed_word(pcm, frame * 4);
        const auto right = signed_word(pcm, frame * 4 + 2);
        const auto peak = static_cast<std::size_t>(std::max(
            left < 0 ? -left : left, right < 0 ? -right : right));
        if (peak == 0) {
            ++result[0];
        } else {
            result[1] = std::max(result[1], peak);
            if (result[2] == frames) {
                result[2] = frame;
            }
            result[3] = frame;
        }
    }
    return result;
}

std::vector<unsigned char> pcm_gain(Bytes pcm, std::uint32_t numerator, std::uint32_t denominator) {
    if (pcm.size() % 4 != 0 || denominator == 0) {
        throw std::invalid_argument("Gain requires complete stereo frames and a positive divisor");
    }
    std::vector<unsigned char> result(pcm.size());
    for (std::size_t index = 0; index < pcm.size(); index += 2) {
        const auto value = std::int64_t(signed_word(pcm, index)) * numerator / denominator;
        put_word(result, index, std::clamp<std::int64_t>(value, -32768, 32767));
    }
    return result;
}

std::pair<std::vector<unsigned char>, std::array<double, 8>> pcm_deemphasis(
    Bytes pcm, std::array<double, 8> state) {
    if (pcm.size() % 4 != 0 || std::any_of(state.begin(), state.end(), [](double v) {
            return !std::isfinite(v) || std::abs(v) > 1e9;
        })) {
        throw std::invalid_argument("De-emphasis requires complete stereo frames and finite filter history");
    }
    // 44.1 kHz approximation of the CD 50/15 us response. Floating-point
    // history is independent for each channel; quantization is output-only.
    constexpr double b0 = 0.4603507788631885;
    constexpr double b1 = -0.2844082119124985;
    constexpr double b2 = 0.03388877229118691;
    constexpr double a1 = -1.054291462785691;
    constexpr double a2 = 0.2641228020275684;
    std::vector<unsigned char> output(pcm.size());
    for (std::size_t index = 0; index < pcm.size(); index += 4) {
        for (std::size_t channel = 0; channel < 2; ++channel) {
            auto* history = state.data() + channel * 4;
            const double input = signed_word(pcm, index + channel * 2);
            const double value = b0 * input + b1 * history[0] + b2 * history[1]
                - a1 * history[2] - a2 * history[3];
            history[1] = history[0];
            history[0] = input;
            history[3] = history[2];
            history[2] = value;
            const auto sample = std::llround(std::clamp(value, -32768.0, 32767.0));
            put_word(output, index + channel * 2, sample);
        }
    }
    return {std::move(output), state};
}

std::vector<unsigned char> pcm_fade(
    Bytes pcm, std::uint64_t first, std::uint64_t frames,
    std::uint64_t fade_in, std::uint64_t fade_out) {
    if (pcm.size() % 4 != 0 || frames == 0 || first > frames || pcm.size() / 4 > frames - first) {
        throw std::invalid_argument("Fade block is outside the complete stereo extent");
    }
    std::vector<unsigned char> result(pcm.size());
    for (std::size_t index = 0; index < pcm.size(); index += 4) {
        const auto position = first + index / 4;
        for (std::size_t channel = 0; channel < 4; channel += 2) {
            auto value = signed_word(pcm, index + channel);
            if (fade_out != 0 && (fade_out > frames || position > frames - fade_out)) {
                value = attenuate(value, frames - position, fade_out);
            }
            if (position < fade_in) {
                value = attenuate(value, position, fade_in);
            }
            put_word(result, index + channel, value);
        }
    }
    return result;
}

}  // namespace oac
