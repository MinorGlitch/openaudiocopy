#include "optical.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;
using namespace oac::optical;

namespace {

[[noreturn]] void raise_optical(const py::object& kind, const OpticalError& error) {
    auto instance = kind(error.what());
    instance.attr("code") = error.code;
    PyErr_SetObject(kind.ptr(), instance.ptr());
    throw py::error_already_set();
}

template <class Function>
auto native_call(const py::object& kind, Function function) {
    try {
        py::gil_scoped_release unlock;
        return function();
    } catch (const OpticalError& error) {
        raise_optical(kind, error);
    }
}

py::bytes bytes(const std::vector<std::uint8_t>& value) {
    return py::bytes(reinterpret_cast<const char*>(value.data()), value.size());
}

}  // namespace

PYBIND11_MODULE(_native, module) {
    module.doc() = "Owned macOS optical commands with guarded insertion continuity.";
    auto error = py::reinterpret_steal<py::object>(
        PyErr_NewException("openaudiocopy_optical.OpticalError", PyExc_RuntimeError, nullptr));
    if (!error) {
        throw py::error_already_set();
    }
    module.attr("OpticalError") = error;

    py::class_<MacOSDrive>(module, "MacOSDrive")
        .def(py::init([error](std::uint64_t registry_id) {
            return native_call(error, [&] { return std::make_unique<MacOSDrive>(registry_id); });
        }),
            py::arg("registry_id"))
        .def(
            "acquire",
            [error](MacOSDrive& drive, std::uint64_t expected_media_id, const std::string& bsd_name,
                const py::function& cancelled) {
                const Cancelled check = [&cancelled] {
                    py::gil_scoped_acquire lock;
                    return cancelled().cast<bool>();
                };
                native_call(error, [&] { drive.acquire(expected_media_id, bsd_name, check); });
            },
            py::arg("expected_media_id"), py::arg("bsd_name"), py::arg("cancelled"))
        .def(
            "command",
            [error](MacOSDrive& drive, const py::bytes& cdb, std::size_t capacity,
                std::uint32_t timeout_ms) {
                const auto data = cdb.cast<std::string>();
                const std::span<const std::uint8_t> view(
                    reinterpret_cast<const std::uint8_t*>(data.data()), data.size());
                const auto result =
                    native_call(error, [&] { return drive.command(view, capacity, timeout_ms); });
                return py::make_tuple(result.io_return, result.service_response, result.task_status,
                    result.transferred, bytes(result.sense), bytes(result.data));
            },
            py::arg("cdb"), py::arg("capacity"), py::arg("timeout_ms"))
        .def("close",
            [error](
                MacOSDrive& drive) { return native_call(error, [&] { return drive.close(); }); })
        .def_property_readonly("media_unchanged",
            [error](const MacOSDrive& drive) {
                return native_call(error, [&] { return drive.media_unchanged(); });
            })
        .def_property_readonly("cleanup_error", [error](const MacOSDrive& drive) {
            return native_call(error, [&] { return drive.cleanup_error(); });
        });
}
