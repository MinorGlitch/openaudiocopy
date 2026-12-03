#pragma once
#define NOMINMAX
#include <windows.h>
#include <imapi2.h>
#include <wrl/client.h>
#include <cstdio>
#include <sstream>
#include <limits>
#include "writer.hpp"

namespace oac {
template<class T> using Com = Microsoft::WRL::ComPtr<T>;
inline void checked(HRESULT result, const char* operation) {
    if (FAILED(result)) {
        std::ostringstream message;
        message << operation << " failed (0x" << std::hex << static_cast<unsigned long>(result) << ")";
        throw std::runtime_error(message.str());
    }
}
inline void wincheck(BOOL result, const char* operation) {
    if (!result) checked(HRESULT_FROM_WIN32(GetLastError()), operation);
}
template<class Interface, class Class> Com<Interface> create() {
    Com<Interface> result;
    checked(CoCreateInstance(__uuidof(Class), nullptr, CLSCTX_INPROC_SERVER,
        IID_PPV_ARGS(result.GetAddressOf())), "Creating IMAPI object");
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
        if (!value) throw std::bad_alloc();
    }
    ~BString() { SysFreeString(value); }
    BString(const BString&) = delete;
};
struct Handle {
    HANDLE value;
    explicit Handle(const std::wstring& path, DWORD access = 0) : value(CreateFileW(path.c_str(), access,
        FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING, 0, nullptr)) {
        if (value == INVALID_HANDLE_VALUE) wincheck(FALSE, "Opening optical device");
    }
    ~Handle() { if (value != INVALID_HANDLE_VALUE) CloseHandle(value); }
    Handle(const Handle&) = delete;
};
inline std::string utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (!size) wincheck(FALSE, "Converting recorder identity");
    std::string result(size, '\0');
    wincheck(WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), result.data(), size, nullptr, nullptr), "Converting recorder identity");
    return result;
}
inline std::vector<LONG> numbers(SAFEARRAY* array) {
    struct Owner { SAFEARRAY* p; ~Owner() { if (p) SafeArrayDestroy(p); } } owner{array};
    if (!array || SafeArrayGetDim(array) != 1) throw std::runtime_error("Invalid recorder capability list");
    LONG first, last;
    checked(SafeArrayGetLBound(array, 1, &first), "Reading capability list");
    checked(SafeArrayGetUBound(array, 1, &last), "Reading capability list");
    if (last - static_cast<std::int64_t>(first) >= 4096) throw std::runtime_error("Recorder capability list exceeds limit");
    VARTYPE type;
    checked(SafeArrayGetVartype(array, &type), "Reading capability type");
    std::vector<LONG> result;
    for (std::int64_t position = first; position <= last; ++position) {
        LONG i = static_cast<LONG>(position);
        if (type == VT_UI4) {
            ULONG value;
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            if (value > static_cast<ULONG>(std::numeric_limits<LONG>::max()))
                throw std::runtime_error("Recorder capability exceeds supported range");
            result.push_back(static_cast<LONG>(value));
        } else if (type == VT_I4) {
            LONG value;
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            result.push_back(value);
        } else if (type == VT_VARIANT) {
            VARIANT value;
            VariantInit(&value);
            checked(SafeArrayGetElement(array, &i, &value), "Reading capability");
            bool valid = value.vt == VT_I4 || (value.vt == VT_UI4 &&
                value.ulVal <= static_cast<ULONG>(std::numeric_limits<LONG>::max()));
            LONG number = value.vt == VT_I4 ? value.lVal : static_cast<LONG>(value.ulVal);
            VariantClear(&value);
            if (!valid) throw std::runtime_error("Invalid recorder capability value");
            result.push_back(number);
        } else throw std::runtime_error("Invalid recorder capability type");
    }
    return result;
}

inline void check_disc_information(const BYTE* bytes, ULONG received) {
    if (!bytes || received < 24 || received > 65536)
        throw std::runtime_error("Incomplete disc information");
    auto declared = static_cast<unsigned>(bytes[0]) * 256 + bytes[1] + 2;
    if (declared < 24 || declared > received)
        throw std::runtime_error("Invalid disc information length");
}

// MMC READ DISC INFORMATION as EAC's Display CD-R Information shows it: disc
// status (byte 2, bits 0-1) and disc type (byte 8). Null where it says nothing.
inline Json disc_details(const BYTE* bytes, ULONG received) {
    check_disc_information(bytes, received);
    Json result = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}};
    switch (bytes[2] & 3) {
        case 0: result["status"] = "empty"; result["used"] = 0; break;
        case 1: result["status"] = "open"; break;
        case 2: result["status"] = "finished"; break;
        default: break;
    }
    switch (bytes[8]) {
        case 0x00: result["disc_type"] = "CD-DA or CD-ROM"; break;
        case 0x10: result["disc_type"] = "CD-I"; break;
        case 0x20: result["disc_type"] = "CD-ROM XA"; break;
        default: break;
    }
    return result;
}

// MMC READ TOC/PMA/ATIP in ATIP format with MSF addresses: the start time of
// the lead-in (bytes 8-10) identifies the disc's manufacturer. Null when the
// response holds no valid lead-in, as on pressed discs.
inline Json atip_lead_in(const BYTE* bytes, ULONG received) {
    if (!bytes || received < 12 || received > 65536) return nullptr;
    auto declared = static_cast<unsigned>(bytes[0]) * 256 + bytes[1] + 2;
    if (declared < 12 || declared > received) return nullptr;
    int minute = bytes[8], second = bytes[9], frame = bytes[10];
    if (minute < 90 || minute > 99 || second >= 60 || frame >= 75) return nullptr;
    char text[16];
    std::snprintf(text, sizeof(text), "%02d:%02d:%02d", minute, second, frame);
    return std::string(text);
}

inline LONG disc_capacity(const BYTE* bytes, ULONG received) {
    check_disc_information(bytes, received);
    // MMC READ DISC INFORMATION: last possible lead-out, binary MSF for CD.
    int minute = bytes[21], second = bytes[22], frame = bytes[23];
    if (minute > 99 || second >= 60 || frame >= 75)
        throw std::runtime_error("Invalid disc lead-out position");
    LONG sectors = (minute * 60 + second) * 75 + frame - 150;
    if (sectors <= 0) throw std::runtime_error("Invalid blank disc capacity");
    return sectors;
}

struct WindowsRecorder {
    Com<IDiscRecorder2> recorder;
    std::string identifier, name;
    std::wstring path;
    std::uint64_t arrival;
};
std::vector<WindowsRecorder> windows_recorders();
std::string media_generation(const WindowsRecorder& device);
Com<IStream> raw_stream(const Plan& plan);
} // namespace oac
