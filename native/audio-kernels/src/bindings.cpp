#include "kernels.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <string_view>

namespace py = pybind11;

void bind_spectral(py::module_& module);
void bind_loudness(py::module_& module);

namespace {

oac::Bytes bytes_view(const py::bytes& value) {
    // Retain the immutable Python bytes argument throughout the GIL-free call.
    // No writable buffer or Python-owned state is accessed by a calculation.
    const auto text = static_cast<std::string_view>(value);
    return {reinterpret_cast<const unsigned char*>(text.data()), text.size()};
}

}  // namespace

PYBIND11_MODULE(_native, module) {
    bind_spectral(module);
    bind_loudness(module);
    module.def("matching_word_prefix", [](const py::bytes& left, const py::bytes& right,
                                           std::size_t left_word, std::size_t right_word,
                                           std::size_t max_words) {
        return oac::matching_word_prefix(bytes_view(left), bytes_view(right),
                                         left_word, right_word, max_words);
    }, py::arg("left"), py::arg("right"), py::arg("left_word"), py::arg("right_word"),
       py::arg("max_words"));
    module.def("competing_fragment", [](const py::bytes& left, const py::bytes& left_flags,
                                          const py::bytes& right, const py::bytes& right_flags,
                                          std::size_t words) {
        return oac::competing_fragment(bytes_view(left), bytes_view(left_flags),
                                         bytes_view(right), bytes_view(right_flags), words);
    }, py::arg("left").noconvert(), py::arg("left_flags").noconvert(),
       py::arg("right").noconvert(), py::arg("right_flags").noconvert(), py::arg("words"));
    module.def("fragment_occurrences", [](const py::bytes& left, const py::bytes& left_flags,
                                          const py::bytes& right, const py::bytes& right_flags,
                                          std::size_t words) {
        return oac::fragment_occurrences(bytes_view(left), bytes_view(left_flags),
                                         bytes_view(right), bytes_view(right_flags), words);
    }, py::arg("left").noconvert(), py::arg("left_flags").noconvert(),
       py::arg("right").noconvert(), py::arg("right_flags").noconvert(), py::arg("words"));
    module.def("pcm_deemphasis", [](const py::bytes& pcm, const std::array<double, 8>& state) {
        const auto data = bytes_view(pcm);
        std::pair<std::vector<unsigned char>, std::array<double, 8>> result;
        {
            const py::gil_scoped_release release;
            result = oac::pcm_deemphasis(data, state);
        }
        return py::make_tuple(
            py::bytes(reinterpret_cast<const char*>(result.first.data()), result.first.size()),
            py::tuple(py::cast(result.second)));
    }, py::arg("pcm").noconvert(), py::arg("state"));
    module.def("pcm_silence", [](const py::bytes& pcm) {
        const auto data = bytes_view(pcm);
        std::array<std::size_t, 4> result;
        {
            const py::gil_scoped_release release;
            result = oac::pcm_silence(data);
        }
        return py::tuple(py::cast(result));
    }, py::arg("pcm").noconvert());

    module.def("pcm_gain", [](const py::bytes& pcm, std::uint32_t numerator, std::uint32_t denominator) {
        const auto data = bytes_view(pcm);
        std::vector<unsigned char> result;
        {
            const py::gil_scoped_release release;
            result = oac::pcm_gain(data, numerator, denominator);
        }
        return py::bytes(reinterpret_cast<const char*>(result.data()), result.size());
    }, py::arg("pcm").noconvert(), py::arg("numerator"), py::arg("denominator"));

    module.def("pcm_fade", [](const py::bytes& pcm, std::uint64_t first, std::uint64_t frames,
                              std::uint64_t fade_in, std::uint64_t fade_out) {
        const auto data = bytes_view(pcm);
        std::vector<unsigned char> result;
        {
            const py::gil_scoped_release release;
            result = oac::pcm_fade(data, first, frames, fade_in, fade_out);
        }
        return py::bytes(reinterpret_cast<const char*>(result.data()), result.size());
    }, py::arg("pcm").noconvert(), py::arg("first"), py::arg("frames"),
       py::arg("fade_in"), py::arg("fade_out"));

    module.def("pcm_peak", [](const py::bytes& pcm) {
        const auto data = bytes_view(pcm);
        const py::gil_scoped_release release;
        return oac::pcm_peak(data);
    }, py::arg("pcm").noconvert());

    module.def("locator", [](const std::vector<std::uint16_t>& syndrome) {
        std::vector<std::uint16_t> result;
        {
            const py::gil_scoped_release release;
            result = oac::locator(syndrome);
        }
        return py::tuple(py::cast(result));
    }, py::arg("syndrome"));

    module.def("shift_syndrome", [](const std::vector<std::uint16_t>& values,
                                    std::uint16_t first, std::uint16_t last,
                                    const std::vector<std::array<std::uint16_t, 3>>& powers,
                                    bool forward) {
        std::vector<std::uint16_t> result;
        {
            const py::gil_scoped_release release;
            result = oac::shift_syndrome(values, first, last, powers, forward);
        }
        return py::tuple(py::cast(result));
    }, py::arg("values"), py::arg("first"), py::arg("last"), py::arg("powers"), py::arg("forward"));

    module.def("accuraterip", [](const py::bytes& pcm, std::size_t first,
                                 std::size_t count, std::uint64_t weight) {
        const auto data = bytes_view(pcm);
        const py::gil_scoped_release release;
        return oac::accuraterip(data, first, count, weight);
    }, py::arg("pcm").noconvert(), py::arg("first"), py::arg("count"), py::arg("weight"));

    module.def("accuraterip_sums", [](const py::bytes& pcm, std::size_t first,
                                      std::size_t count) {
        const auto data = bytes_view(pcm);
        const py::gil_scoped_release release;
        return oac::accuraterip_sums(data, first, count);
    }, py::arg("pcm").noconvert(), py::arg("first"), py::arg("count"));

    py::class_<oac::Syndromes>(module, "Syndromes")
        .def(py::init<std::size_t, std::size_t>(), py::arg("lanes"), py::arg("count"))
        .def("update", [](oac::Syndromes& state, const py::bytes& pcm) {
            const auto data = bytes_view(pcm);
            const py::gil_scoped_release release;
            state.update(data);
        }, py::arg("pcm").noconvert())
        .def("column", [](const oac::Syndromes& state, std::size_t lane) {
            std::vector<std::uint16_t> result;
            {
                const py::gil_scoped_release release;
                result = state.column(lane);
            }
            return py::tuple(py::cast(result));
        }, py::arg("lane"));
}
