#include "ebur128.h"
#include "samples.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string_view>
#include <vector>

namespace py = pybind11;

namespace {
// Stereo frames passed to libebur128 per call: a tenth of a second.
constexpr std::size_t block_frames = 4410;

class LoudnessBlocks {
public:
    LoudnessBlocks() : state_(ebur128_init(2, 44100, EBUR128_MODE_M)) {
        if (!state_) {
            throw std::bad_alloc();
        }
    }
    ~LoudnessBlocks() { ebur128_destroy(&state_); }
    LoudnessBlocks(const LoudnessBlocks&) = delete;
    LoudnessBlocks& operator=(const LoudnessBlocks&) = delete;

    std::pair<std::vector<double>, double> update(std::string_view pcm) {
        if (pcm.size() % 4 != 0) {
            throw std::invalid_argument("Incomplete stereo frame");
        }
        const std::lock_guard lock(mutex_);
        std::vector<double> blocks;
        double peak = 0;
        std::size_t offset = 0;
        std::vector<short> samples(block_frames * 2);
        while (offset < pcm.size()) {
            const auto count = std::min<std::size_t>((pcm.size() - offset) / 4, remaining_);
            for (std::size_t i = 0; i < count * 2; ++i) {
                const auto sample = oac::sample_at(pcm.data() + offset + i * 2);
                samples[i] = static_cast<short>(sample);
                peak = std::max(peak, static_cast<double>(std::abs(sample)) / 32768.0);
            }
            if (ebur128_add_frames_short(state_, samples.data(), count) != EBUR128_SUCCESS) {
                throw std::runtime_error("Loudness filtering failed");
            }
            frames_ += count;
            remaining_ -= count;
            offset += count * 4;
            if (remaining_ == 0) {
                remaining_ = 4410;
                if (frames_ >= 17640) {
                    double value;
                    if (ebur128_loudness_momentary(state_, &value) != EBUR128_SUCCESS) {
                        throw std::runtime_error("Loudness measurement failed");
                    }
                    blocks.push_back(value);
                }
            }
        }
        return {blocks, peak};
    }

private:
    ebur128_state* state_;
    std::mutex mutex_;
    std::uint64_t frames_ = 0;
    std::size_t remaining_ = 4410;
};
}  // namespace

void bind_loudness(py::module_& module) {
    module.def(
        "integrated_loudness",
        [](const py::bytes& blocks) {
            const auto data = static_cast<std::string_view>(blocks);
            const py::gil_scoped_release release;
            if (data.size() % 8) {
                throw std::invalid_argument("Incomplete loudness block");
            }
            const auto energy_at = [&](std::size_t offset) {
                std::uint64_t word = 0;
                for (unsigned int i = 0; i < 8; ++i) {
                    word |= std::uint64_t(static_cast<unsigned char>(data[offset + i])) << (i * 8);
                }
                const double value = std::bit_cast<double>(word);
                if (!std::isfinite(value) || value <= 0) {
                    throw std::invalid_argument("Invalid loudness block energy");
                }
                return value;
            };
            if (data.empty()) {
                return -HUGE_VAL;
            }
            long double sum = 0;
            for (std::size_t i = 0; i < data.size(); i += 8) {
                sum += energy_at(i);
            }
            // Each block is eight bytes of double-precision energy.
            const std::size_t stored = data.size() / 8;
            const auto block_count = static_cast<long double>(stored);
            const double gate = static_cast<double>(sum / block_count * 0.1L);
            sum = 0;
            std::size_t count = 0;
            for (std::size_t i = 0; i < data.size(); i += 8) {
                const double value = energy_at(i);
                if (value >= gate) {
                    sum += value;
                    ++count;
                }
            }
            if (!count) {
                return -HUGE_VAL;
            }
            const auto mean = static_cast<double>(sum / static_cast<long double>(count));
            return 10 * std::log10(mean) - 0.691;
        },
        py::arg("blocks").noconvert());
    py::class_<LoudnessBlocks>(module, "LoudnessBlocks")
        .def(py::init<>())
        .def(
            "update",
            [](LoudnessBlocks& state, const py::bytes& pcm) {
                const auto data = static_cast<std::string_view>(pcm);
                std::pair<std::vector<double>, double> result;
                {
                    const py::gil_scoped_release release;
                    result = state.update(data);
                }
                return py::make_tuple(py::tuple(py::cast(result.first)), result.second);
            },
            py::arg("pcm").noconvert());
}
