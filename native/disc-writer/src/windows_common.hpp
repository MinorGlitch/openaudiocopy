#pragma once
#define NOMINMAX
#include "mmc.hpp"
#include "raw_image.hpp"
#include <cstdio>
#include <imapi2.h>
#include <imapi2error.h>
#include <limits>
#include <sstream>
#include <windows.h>
#include <wrl/client.h>

namespace oac {
template <class T>
using Com = Microsoft::WRL::ComPtr<T>;
inline void checked(HRESULT result, const char* operation) {
    if (FAILED(result)) {
        std::ostringstream message;
        message << operation << " failed (0x" << std::hex << static_cast<unsigned long>(result)
                << ")";
        throw std::runtime_error(message.str());
    }
}
// IMAPI answers a command the drive refused with a success code and the
// drive's sense data, which the raw writer needs to see as a refusal.
inline void command_checked(HRESULT result, const BYTE (&sense)[18], const char* operation) {
    if (result == S_IMAPI_COMMAND_HAS_SENSE_DATA) {
        throw mmc::CommandError(operation, mmc::parse_sense(sense, sizeof(sense)));
    }
    checked(result, operation);
}
inline void wincheck(BOOL result, const char* operation) {
    if (!result) {
        checked(HRESULT_FROM_WIN32(GetLastError()), operation);
    }
}
template <class Interface, class Class>
Com<Interface> create() {
    Com<Interface> result;
    checked(CoCreateInstance(__uuidof(Class), nullptr, CLSCTX_INPROC_SERVER,
                IID_PPV_ARGS(result.GetAddressOf())),
        "Creating IMAPI object");
    return result;
}
struct Apartment {
    Apartment() { checked(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "Initializing COM"); }
    ~Apartment() { CoUninitialize(); }
};
struct BString {
    BSTR value = nullptr;
    BString() = default;
    explicit BString(const wchar_t* text) : value(SysAllocString(text)) {
        if (!value) {
            throw std::bad_alloc();
        }
    }
    ~BString() { SysFreeString(value); }
    BString(const BString&) = delete;
};
struct Handle {
    HANDLE value;
    explicit Handle(const std::wstring& path, DWORD access = 0)
        : value(CreateFileW(path.c_str(), access, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
              OPEN_EXISTING, 0, nullptr)) {
        if (value == INVALID_HANDLE_VALUE) {
            wincheck(FALSE, "Opening optical device");
        }
    }
    ~Handle() {
        if (value != INVALID_HANDLE_VALUE) {
            CloseHandle(value);
        }
    }
    Handle(const Handle&) = delete;
};
inline std::string utf8(const std::wstring& value) {
    if (value.empty()) {
        return {};
    }
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (!size) {
        wincheck(FALSE, "Converting recorder identity");
    }
    std::string result(size, '\0');
    wincheck(WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
                 static_cast<int>(value.size()), result.data(), size, nullptr, nullptr),
        "Converting recorder identity");
    return result;
}
inline std::vector<LONG> numbers(SAFEARRAY* array) {
    struct Owner {
        SAFEARRAY* p;
        ~Owner() {
            if (p) {
                SafeArrayDestroy(p);
            }
        }
    } owner{array};
    if (!array || SafeArrayGetDim(array) != 1) {
        throw std::runtime_error("Invalid recorder capability list");
    }
    LONG first, last;
    checked(SafeArrayGetLBound(array, 1, &first), "Reading capability list");
    checked(SafeArrayGetUBound(array, 1, &last), "Reading capability list");
    if (last - static_cast<std::int64_t>(first) >= 4096) {
        throw std::runtime_error("Recorder capability list exceeds limit");
    }
    VARTYPE type;
    checked(SafeArrayGetVartype(array, &type), "Reading capability type");
    std::vector<LONG> result;
    for (std::int64_t position = first; position <= last; ++position) {
        LONG i = static_cast<LONG>(position);
        if (type == VT_UI4) {
            ULONG value;
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            if (value > static_cast<ULONG>(std::numeric_limits<LONG>::max())) {
                throw std::runtime_error("Recorder capability exceeds supported range");
            }
            result.push_back(static_cast<LONG>(value));
        } else if (type == VT_I4) {
            LONG value;
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            result.push_back(value);
        } else if (type == VT_VARIANT) {
            VARIANT value;
            VariantInit(&value);
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            bool valid = value.vt == VT_I4 ||
                         (value.vt == VT_UI4 &&
                             value.ulVal <= static_cast<ULONG>(std::numeric_limits<LONG>::max()));
            LONG number = value.vt == VT_I4 ? value.lVal : static_cast<LONG>(value.ulVal);
            VariantClear(&value);
            if (!valid) {
                throw std::runtime_error("Invalid recorder capability value");
            }
            result.push_back(number);
        } else {
            throw std::runtime_error("Invalid recorder capability type");
        }
    }
    return result;
}

struct WindowsRecorder {
    Com<IDiscRecorder2> recorder;
    std::string identifier, name;
    std::wstring path;
    std::uint64_t arrival;
};
std::vector<WindowsRecorder> windows_recorders();
std::string media_generation(const WindowsRecorder& device);
Com<IStream> raw_stream(const Plan& plan, const LeadIn& lead_in);
}  // namespace oac
