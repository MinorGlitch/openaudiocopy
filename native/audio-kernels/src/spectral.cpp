// Double-precision KISS FFT, with bounded operations and explicit PCM conversion.
#include "kiss_fftr.h"

#include <pybind11/complex.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "samples.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <numbers>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace py = pybind11;

namespace {
// The most stereo frames one analysis call accepts.
constexpr std::size_t maximum_frames = 65536;

using Plan = std::unique_ptr<kiss_fftr_state, decltype(&std::free)>;

void validate_size(std::size_t frames) {
    if (frames < 8 || frames > 65536 || !std::has_single_bit(frames)) {
        throw std::invalid_argument("FFT size must be a power of two from 8 to 65536");
    }
}

Plan make_plan(std::size_t frames, bool inverse) {
    validate_size(frames);
    auto result =
        Plan(kiss_fftr_alloc(static_cast<int>(frames), inverse, nullptr, nullptr), &std::free);
    if (!result) {
        throw std::bad_alloc();
    }
    return result;
}

class RealFFT {
public:
    explicit RealFFT(std::size_t frames)
        : frames_(frames), forward_(make_plan(frames, false)), inverse_(make_plan(frames, true)) {}

    std::vector<std::complex<double>> forward(const std::vector<double>& samples) {
        if (samples.size() != frames_) {
            throw std::invalid_argument("Wrong number of FFT samples");
        }
        for (const auto value : samples) {
            if (!std::isfinite(value)) {
                throw std::invalid_argument("FFT samples must be finite");
            }
        }

        std::vector<kiss_fft_cpx> bins(frames_ / 2 + 1);
        {
            const std::lock_guard lock(mutex_);
            kiss_fftr(forward_.get(), samples.data(), bins.data());
        }
        std::vector<std::complex<double>> result;
        result.reserve(bins.size());
        for (const auto bin : bins) {
            result.emplace_back(bin.r, bin.i);
        }
        return result;
    }

    std::vector<double> inverse(const std::vector<std::complex<double>>& spectrum) {
        if (spectrum.size() != frames_ / 2 + 1) {
            throw std::invalid_argument("Wrong number of inverse FFT bins");
        }
        if (spectrum.front().imag() != 0 || spectrum.back().imag() != 0) {
            throw std::invalid_argument("DC and Nyquist bins must be real");
        }

        std::vector<kiss_fft_cpx> bins;
        bins.reserve(spectrum.size());
        for (const auto value : spectrum) {
            if (!std::isfinite(value.real()) || !std::isfinite(value.imag())) {
                throw std::invalid_argument("Inverse FFT bins must be finite");
            }
            bins.push_back({value.real(), value.imag()});
        }

        std::vector<double> result(frames_);
        {
            const std::lock_guard lock(mutex_);
            kiss_fftri(inverse_.get(), bins.data(), result.data());
        }
        for (auto& sample : result) {
            sample /= static_cast<double>(frames_);
        }
        return result;
    }

private:
    std::size_t frames_;
    Plan forward_;
    Plan inverse_;
    std::mutex mutex_;
};

class PopBands {
public:
    explicit PopBands(const std::vector<double>& window) : plan_(make_plan(frames_, false)) {
        if (window.size() != frames_) {
            throw std::invalid_argument("Pop analysis requires a 256-frame window");
        }
        for (std::size_t i = 0; i < frames_; ++i) {
            if (!std::isfinite(window[i])) {
                throw std::invalid_argument("Pop window coefficients must be finite");
            }
            window_[i] = window[i];
        }
    }

    std::array<double, 4> levels(std::string_view pcm, std::size_t first, std::size_t channel) {
        if (pcm.size() % 4 != 0 || pcm.size() < frames_ * 4 || pcm.size() > maximum_frames * 4 ||
            first > pcm.size() / 4 - frames_ || channel > 1) {
            throw std::invalid_argument("Invalid PCM range for pop analysis");
        }

        const std::lock_guard lock(mutex_);
        for (std::size_t i = 0; i < frames_; ++i) {
            samples_[i] =
                oac::sample_at(pcm.data() + 2 * (2 * (first + i) + channel)) * window_[i] / 32768.;
        }
        kiss_fftr(plan_.get(), samples_.data(), bins_.data());

        std::array<double, 4> result{};
        for (std::size_t band = 0; band < result.size(); ++band) {
            // Compensated addition retains Python's accurate sum of each band.
            double sum = 0;
            double correction = 0;
            for (std::size_t i = band * 32; i < (band + 1) * 32; ++i) {
                const auto magnitude = std::hypot(bins_[i].r, bins_[i].i);
                const auto level = 20 * std::log10(std::max(1e-13, 4 * magnitude / frames_));
                const auto next = sum + level;
                if (std::abs(sum) >= std::abs(level)) {
                    correction += (sum - next) + level;
                } else {
                    correction += (level - next) + sum;
                }
                sum = next;
            }
            result[band] = std::max(-84., (sum + correction) / 32);
        }
        return result;
    }

private:
    static constexpr std::size_t frames_ = 256;
    Plan plan_;
    std::array<double, frames_> window_{};
    std::array<double, frames_> samples_{};
    std::array<kiss_fft_cpx, frames_ / 2 + 1> bins_{};
    std::mutex mutex_;
};

void append_float(std::string& destination, float value) {
    const auto bits = std::bit_cast<std::uint32_t>(value);
    for (unsigned shift = 0; shift < 32; shift += 8) {
        destination.push_back(static_cast<char>((bits >> shift) & 255));
    }
}

class SpectralPower {
public:
    explicit SpectralPower(std::size_t frames)
        : frames_(frames), plan_(make_plan(frames, false)), window_(frames), samples_(frames),
          bins_(frames / 2 + 1) {
        if (frames < 256 || frames > 16384) {
            throw std::invalid_argument("Spectral window must be from 256 to 16384 frames");
        }
        for (std::size_t i = 0; i < frames; ++i) {
            window_[i] = .5 - .5 * std::cos(2 * std::numbers::pi * static_cast<double>(i) /
                                            static_cast<double>(frames));
            window_sum_ += window_[i];
        }
        for (auto& channel : powers_) {
            channel.resize(bins_.size());
        }
    }

    void add(std::string_view pcm, std::size_t hop, std::size_t columns) {
        validate_batch(pcm, hop, columns);
        const std::lock_guard lock(mutex_);
        if (columns > 1000000000 - count_) {
            throw std::invalid_argument("Too many averaged spectral windows");
        }
        for (std::size_t column = 0; column < columns; ++column) {
            for (std::size_t channel = 0; channel < 2; ++channel) {
                transform(pcm, column * hop, channel);
                for (std::size_t bin = 0; bin < bins_.size(); ++bin) {
                    powers_[channel][bin] += power(bin);
                }
            }
        }
        count_ += columns;
    }

    std::array<std::string, 2> finish() {
        const std::lock_guard lock(mutex_);
        if (!count_) {
            throw std::invalid_argument("No spectral windows to average");
        }
        std::array<std::string, 2> result;
        for (std::size_t channel = 0; channel < 2; ++channel) {
            result[channel].reserve(bins_.size() * 4);
            for (const auto value : powers_[channel]) {
                append_float(result[channel], decibels(value / static_cast<double>(count_)));
            }
        }
        return result;
    }

    std::array<std::string, 2> tile(std::string_view pcm, std::size_t hop, std::size_t columns) {
        validate_batch(pcm, hop, columns);
        const std::lock_guard lock(mutex_);
        std::array<std::string, 2> result;
        for (auto& channel : result) {
            channel.reserve(columns * bins_.size() * 4);
        }
        for (std::size_t column = 0; column < columns; ++column) {
            for (std::size_t channel = 0; channel < 2; ++channel) {
                transform(pcm, column * hop, channel);
                for (std::size_t bin = 0; bin < bins_.size(); ++bin) {
                    append_float(result[channel], decibels(power(bin)));
                }
            }
        }
        return result;
    }

private:
    void validate_batch(std::string_view pcm, std::size_t hop, std::size_t columns) const {
        if (hop < 1 || hop > frames_ || columns < 1 || columns > 256) {
            throw std::invalid_argument("Invalid spectral batch dimensions");
        }
        if (pcm.size() != 4 * (frames_ + (columns - 1) * hop)) {
            throw std::invalid_argument("Spectral PCM length differs from its window grid");
        }
    }

    void transform(std::string_view pcm, std::size_t first, std::size_t channel) {
        for (std::size_t i = 0; i < frames_; ++i) {
            samples_[i] =
                oac::sample_at(pcm.data() + 2 * (2 * (first + i) + channel)) / 32768. * window_[i];
        }
        kiss_fftr(plan_.get(), samples_.data(), bins_.data());
    }

    double power(std::size_t bin) const {
        // Interior positive bins represent both conjugate frequencies.
        const auto factor = bin == 0 || bin + 1 == bins_.size() ? 1. : 2.;
        const auto scale = factor / window_sum_;
        return (bins_[bin].r * bins_[bin].r + bins_[bin].i * bins_[bin].i) * scale * scale;
    }

    static float decibels(double value) {
        return static_cast<float>(10 * std::log10(std::max(value, 1e-20)));
    }

    std::size_t frames_;
    Plan plan_;
    std::vector<double> window_;
    std::vector<double> samples_;
    std::vector<kiss_fft_cpx> bins_;
    std::array<std::vector<double>, 2> powers_;
    double window_sum_ = 0;
    std::size_t count_ = 0;
    std::mutex mutex_;
};

std::array<int, 4> pcm_minmax(std::string_view pcm) {
    if (pcm.empty() || pcm.size() % 4 != 0 || pcm.size() > maximum_frames * 4) {
        throw std::invalid_argument("Peak block must contain 1 to 65536 stereo frames");
    }
    std::array<int, 4> result{32767, -32768, 32767, -32768};
    for (std::size_t frame = 0; frame < pcm.size() / 4; ++frame) {
        for (std::size_t channel = 0; channel < 2; ++channel) {
            const auto sample = oac::sample_at(pcm.data() + 2 * (frame * 2 + channel));
            result[channel * 2] = std::min(result[channel * 2], sample);
            result[channel * 2 + 1] = std::max(result[channel * 2 + 1], sample);
        }
    }
    return result;
}

}  // namespace

void bind_spectral(py::module_& module) {
    py::class_<PopBands>(module, "PopBands")
        .def(py::init<const std::vector<double>&>(), py::arg("window"))
        .def(
            "levels",
            [](PopBands& state, const py::bytes& pcm, std::size_t first, std::size_t channel) {
                const auto data = static_cast<std::string_view>(pcm);
                std::array<double, 4> result;
                {
                    const py::gil_scoped_release release;
                    result = state.levels(data, first, channel);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("pcm").noconvert(), py::arg("first"), py::arg("channel"));

    py::class_<SpectralPower>(module, "SpectralPower")
        .def(py::init<std::size_t>(), py::arg("window_frames"))
        .def(
            "add",
            [](SpectralPower& state, const py::bytes& pcm, std::size_t hop, std::size_t columns) {
                const auto data = static_cast<std::string_view>(pcm);
                const py::gil_scoped_release release;
                state.add(data, hop, columns);
            },
            py::arg("pcm").noconvert(), py::arg("hop_frames"), py::arg("columns"))
        .def("finish", [](SpectralPower& state) {
            std::array<std::string, 2> result;
            {
                const py::gil_scoped_release release;
                result = state.finish();
            }
            return py::make_tuple(py::bytes(result[0]), py::bytes(result[1]));
        });

    py::class_<RealFFT>(module, "RealFFT")
        .def(py::init<std::size_t>(), py::arg("frames"))
        .def(
            "forward",
            [](RealFFT& fft, const std::vector<double>& samples) {
                std::vector<std::complex<double>> result;
                {
                    const py::gil_scoped_release release;
                    result = fft.forward(samples);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("samples"))
        .def(
            "inverse",
            [](RealFFT& fft, const std::vector<std::complex<double>>& spectrum) {
                std::vector<double> result;
                {
                    const py::gil_scoped_release release;
                    result = fft.inverse(spectrum);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("spectrum"));

    module.def(
        "pcm_spectra",
        [](const py::bytes& pcm, std::size_t frames, std::size_t hop, std::size_t columns) {
            const auto data = static_cast<std::string_view>(pcm);
            std::array<std::string, 2> result;
            {
                const py::gil_scoped_release release;
                SpectralPower transform(frames);
                result = transform.tile(data, hop, columns);
            }
            return py::make_tuple(py::bytes(result[0]), py::bytes(result[1]));
        },
        py::arg("pcm").noconvert(), py::arg("window_frames"), py::arg("hop_frames"),
        py::arg("columns"));

    module.def(
        "pcm_minmax",
        [](const py::bytes& pcm) {
            const auto data = static_cast<std::string_view>(pcm);
            std::array<int, 4> result;
            {
                const py::gil_scoped_release release;
                result = pcm_minmax(data);
            }
            return py::tuple(py::cast(result));
        },
        py::arg("pcm").noconvert());
}
