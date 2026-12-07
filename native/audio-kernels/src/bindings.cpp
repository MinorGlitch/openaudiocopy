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

// A block number must be a plain int, not a bool or float. Out-of-range values
// are refused with the caller's message, as an invalid position is.
std::uint32_t block_index(const py::handle& value, const char* message) {
    if (!PyLong_CheckExact(value.ptr())) {
        throw py::value_error(message);
    }
    int overflow = 0;
    const auto number = PyLong_AsLongLongAndOverflow(value.ptr(), &overflow);
    if (overflow != 0 || number < 0 || number > 0xffffffffLL) {
        throw py::value_error(message);
    }
    return static_cast<std::uint32_t>(number);
}

std::vector<oac::Probe> probe_columns(
    const std::vector<std::pair<std::size_t, std::vector<std::uint16_t>>>& probes) {
    std::vector<oac::Probe> columns;
    columns.reserve(probes.size());
    for (const auto& [lane, reference] : probes) {
        columns.push_back({lane, reference});
    }
    return columns;
}

}  // namespace

PYBIND11_MODULE(_native, module) {
    bind_spectral(module);
    bind_loudness(module);
    module.def(
        "pcm_deemphasis",
        [](const py::bytes& pcm, const std::array<double, 8>& state) {
            const auto data = bytes_view(pcm);
            std::pair<std::vector<unsigned char>, std::array<double, 8>> result;
            {
                const py::gil_scoped_release release;
                result = oac::pcm_deemphasis(data, state);
            }
            return py::make_tuple(
                py::bytes(reinterpret_cast<const char*>(result.first.data()), result.first.size()),
                py::tuple(py::cast(result.second)));
        },
        py::arg("pcm").noconvert(), py::arg("state"));
    module.def(
        "pcm_silence",
        [](const py::bytes& pcm) {
            const auto data = bytes_view(pcm);
            std::array<std::size_t, 4> result;
            {
                const py::gil_scoped_release release;
                result = oac::pcm_silence(data);
            }
            return py::tuple(py::cast(result));
        },
        py::arg("pcm").noconvert());

    module.def(
        "pcm_gain",
        [](const py::bytes& pcm, std::uint32_t numerator, std::uint32_t denominator) {
            const auto data = bytes_view(pcm);
            std::vector<unsigned char> result;
            {
                const py::gil_scoped_release release;
                result = oac::pcm_gain(data, numerator, denominator);
            }
            return py::bytes(reinterpret_cast<const char*>(result.data()), result.size());
        },
        py::arg("pcm").noconvert(), py::arg("numerator"), py::arg("denominator"));

    module.def(
        "pcm_fade",
        [](const py::bytes& pcm, std::uint64_t first, std::uint64_t frames, std::uint64_t fade_in,
            std::uint64_t fade_out) {
            const auto data = bytes_view(pcm);
            std::vector<unsigned char> result;
            {
                const py::gil_scoped_release release;
                result = oac::pcm_fade(data, first, frames, fade_in, fade_out);
            }
            return py::bytes(reinterpret_cast<const char*>(result.data()), result.size());
        },
        py::arg("pcm").noconvert(), py::arg("first"), py::arg("frames"), py::arg("fade_in"),
        py::arg("fade_out"));

    module.def(
        "pcm_peak",
        [](const py::bytes& pcm) {
            const auto data = bytes_view(pcm);
            const py::gil_scoped_release release;
            return oac::pcm_peak(data);
        },
        py::arg("pcm").noconvert());

    module.def(
        "locator",
        [](const std::vector<std::uint16_t>& syndrome) {
            std::vector<std::uint16_t> result;
            {
                const py::gil_scoped_release release;
                result = oac::locator(syndrome);
            }
            return py::tuple(py::cast(result));
        },
        py::arg("syndrome"));

    module.def(
        "decode",
        [](const std::vector<std::uint16_t>& syndrome, const py::handle& blocks, bool search_offset,
            const py::sequence& erasures) {
            // Check the block count before the erasures, as the decoder does.
            const auto count = block_index(blocks, "Invalid recovery block count");
            if (count < 1 || count > 65535) {
                throw py::value_error("Invalid recovery block count");
            }
            std::vector<std::uint32_t> positions;
            positions.reserve(erasures.size());
            for (const auto item : erasures) {
                positions.push_back(block_index(item, "Invalid recovery erasure positions"));
            }
            std::vector<std::pair<std::uint32_t, std::uint16_t>> result;
            {
                const py::gil_scoped_release release;
                result = oac::decode(syndrome, count, search_offset, positions);
            }
            return py::tuple(py::cast(result));
        },
        py::arg("syndrome"), py::arg("blocks"), py::kw_only(), py::arg("search_offset") = false,
        py::arg("erasures") = py::tuple());

    module.def(
        "shift_syndrome",
        [](const std::vector<std::uint16_t>& values, std::uint16_t first, std::uint16_t last,
            const std::vector<std::array<std::uint16_t, 3>>& powers, bool forward) {
            std::vector<std::uint16_t> result;
            {
                const py::gil_scoped_release release;
                result = oac::shift_syndrome(values, first, last, powers, forward);
            }
            return py::tuple(py::cast(result));
        },
        py::arg("values"), py::arg("first"), py::arg("last"), py::arg("powers"),
        py::arg("forward"));

    module.def(
        "accuraterip",
        [](const py::bytes& pcm, std::size_t first, std::size_t count, std::uint64_t weight) {
            const auto data = bytes_view(pcm);
            const py::gil_scoped_release release;
            return oac::accuraterip(data, first, count, weight);
        },
        py::arg("pcm").noconvert(), py::arg("first"), py::arg("count"), py::arg("weight"));

    module.def(
        "accuraterip_sums",
        [](const py::bytes& pcm, std::size_t first, std::size_t count) {
            const auto data = bytes_view(pcm);
            const py::gil_scoped_release release;
            return oac::accuraterip_sums(data, first, count);
        },
        py::arg("pcm").noconvert(), py::arg("first"), py::arg("count"));

    module.def(
        "hint_positions",
        [](const oac::WordIntervals& hints, std::int64_t start_word, std::size_t lane,
            std::size_t lanes, std::uint32_t blocks, std::size_t maximum) {
            return py::tuple(
                py::cast(oac::hint_positions(hints, start_word, lane, lanes, blocks, maximum)));
        },
        py::arg("hints"), py::arg("start_word"), py::arg("lane"), py::arg("lanes"),
        py::arg("blocks"), py::arg("maximum"));

    py::class_<oac::CTDBWindow>(module, "CTDBWindow")
        .def(py::init([](const oac::Syndromes& syndromes, const py::bytes& before,
                          const py::bytes& first, const py::bytes& last, const py::bytes& after,
                          const std::vector<std::array<std::uint16_t, 3>>& powers) {
            return oac::CTDBWindow(syndromes, bytes_view(before), bytes_view(first),
                bytes_view(last), bytes_view(after), powers);
        }),
            py::arg("syndromes"), py::arg("before").noconvert(), py::arg("first").noconvert(),
            py::arg("last").noconvert(), py::arg("after").noconvert(), py::arg("powers"))
        .def(
            "column",
            [](const oac::CTDBWindow& window, std::int64_t offset, std::size_t lane) {
                std::vector<std::uint16_t> result;
                {
                    const py::gil_scoped_release release;
                    result = window.column(offset, lane);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("offset"), py::arg("lane"))
        .def(
            "search",
            [](const oac::CTDBWindow& window, const std::vector<std::int64_t>& offsets,
                const std::vector<std::pair<std::size_t, std::vector<std::uint16_t>>>& probes,
                const std::vector<oac::WordIntervals>& hint_sets, std::int64_t start_word,
                std::uint32_t blocks) {
                const auto columns = probe_columns(probes);
                std::vector<std::int64_t> result;
                {
                    const py::gil_scoped_release release;
                    result = window.search(offsets, columns, hint_sets, start_word, blocks);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("offsets"), py::arg("probes"), py::arg("hint_sets"), py::arg("start_word"),
            py::arg("blocks"))
        .def(
            "corrections",
            [](const oac::CTDBWindow& window, std::int64_t offset,
                const std::vector<std::pair<std::size_t, std::vector<std::uint16_t>>>& probes,
                const oac::WordIntervals& hints, std::int64_t start_word, std::uint32_t blocks) {
                const auto columns = probe_columns(probes);
                std::vector<std::pair<std::int64_t, std::uint16_t>> result;
                {
                    const py::gil_scoped_release release;
                    result = window.corrections(offset, columns, hints, start_word, blocks);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("offset"), py::arg("probes"), py::arg("hints"), py::arg("start_word"),
            py::arg("blocks"));

    py::class_<oac::Syndromes>(module, "Syndromes")
        .def(py::init<std::size_t, std::size_t>(), py::arg("lanes"), py::arg("count"))
        .def(
            "update",
            [](oac::Syndromes& state, const py::bytes& pcm) {
                const auto data = bytes_view(pcm);
                const py::gil_scoped_release release;
                state.update(data);
            },
            py::arg("pcm").noconvert())
        .def(
            "column",
            [](const oac::Syndromes& state, std::size_t lane) {
                std::vector<std::uint16_t> result;
                {
                    const py::gil_scoped_release release;
                    result = state.column(lane);
                }
                return py::tuple(py::cast(result));
            },
            py::arg("lane"));
}
