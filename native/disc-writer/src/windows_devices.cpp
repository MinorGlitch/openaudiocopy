#include "windows_common.hpp"

// initguid.h must come before devpkey.h, so that the property keys used here,
// such as DEVPKEY_Device_LastArrivalDate, are defined in this file and not
// only declared. The blank lines keep clang-format from sorting it after.
#include <initguid.h>

#include <devpkey.h>
#include <setupapi.h>
// winioctl.h supplies GUID_DEVINTERFACE_CDROM and the storage ioctls used here.
// ntddcdrm.h must stay out: its ntddstor.h defines the same GUIDs again under
// INITGUID.
#include <algorithm>
#include <cctype>
#include <winioctl.h>

namespace oac {
namespace {
struct DeviceSet {
    HDEVINFO value = SetupDiGetClassDevsW(
        &GUID_DEVINTERFACE_CDROM, nullptr, nullptr, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
    DeviceSet() {
        if (value == INVALID_HANDLE_VALUE) {
            wincheck(FALSE, "Discovering optical devices");
        }
    }
    ~DeviceSet() { SetupDiDestroyDeviceInfoList(value); }
};

WindowsRecorder identify(Com<IDiscRecorder2> recorder) {
    LONG target;
    checked(recorder->get_LegacyDeviceNumber(&target), "Identifying recorder device number");
    DeviceSet devices;
    for (DWORD i = 0;; ++i) {
        SP_DEVICE_INTERFACE_DATA device_interface{};
        device_interface.cbSize = sizeof(device_interface);
        if (!SetupDiEnumDeviceInterfaces(
                devices.value, nullptr, &GUID_DEVINTERFACE_CDROM, i, &device_interface)) {
            if (GetLastError() == ERROR_NO_MORE_ITEMS) {
                break;
            }
            wincheck(FALSE, "Discovering optical interfaces");
        }
        DWORD bytes = 0;
        SetupDiGetDeviceInterfaceDetailW(
            devices.value, &device_interface, nullptr, 0, &bytes, nullptr);
        if (GetLastError() != ERROR_INSUFFICIENT_BUFFER || bytes > 65536 ||
            bytes < sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W)) {
            throw std::runtime_error("Invalid optical interface details");
        }
        std::vector<unsigned char> buffer(bytes);
        auto* detail = reinterpret_cast<SP_DEVICE_INTERFACE_DETAIL_DATA_W*>(buffer.data());
        detail->cbSize = sizeof(*detail);
        SP_DEVINFO_DATA info{};
        info.cbSize = sizeof(info);
        wincheck(SetupDiGetDeviceInterfaceDetailW(
                     devices.value, &device_interface, detail, bytes, nullptr, &info),
            "Reading optical interface");
        std::wstring path(detail->DevicePath);
        Handle handle(path);
        STORAGE_DEVICE_NUMBER number{};
        DWORD received = 0;
        wincheck(DeviceIoControl(handle.value, IOCTL_STORAGE_GET_DEVICE_NUMBER, nullptr, 0, &number,
                     sizeof(number), &received, nullptr),
            "Reading optical device number");
        if (received != sizeof(number) || number.DeviceType != FILE_DEVICE_CD_ROM ||
            number.DeviceNumber != static_cast<DWORD>(target)) {
            continue;
        }

        wchar_t instance[4096];
        wincheck(SetupDiGetDeviceInstanceIdW(devices.value, &info, instance, 4096, nullptr),
            "Reading optical identity");
        auto identifier = utf8(instance);
        // PnP IDs are ASCII; use the same case-insensitive key as our reader.
        for (char& c : identifier) {
            if (static_cast<unsigned char>(c) > 127) {
                throw std::runtime_error("Unsupported PnP identity encoding");
            }
            c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        }
        FILETIME arrival{};
        DEVPROPTYPE type = 0;
        DWORD length = 0;
        wincheck(SetupDiGetDevicePropertyW(devices.value, &info, &DEVPKEY_Device_LastArrivalDate,
                     &type, reinterpret_cast<PBYTE>(&arrival), sizeof(arrival), &length, 0),
            "Reading recorder arrival identity");
        if (type != DEVPROP_TYPE_FILETIME || length != sizeof(arrival)) {
            throw std::runtime_error("Invalid recorder arrival identity");
        }
        BString vendor, product;
        checked(recorder->get_VendorId(&vendor.value), "Reading recorder name");
        checked(recorder->get_ProductId(&product.value), "Reading recorder name");
        auto stamp =
            (static_cast<std::uint64_t>(arrival.dwHighDateTime) << 32) | arrival.dwLowDateTime;
        if (!stamp) {
            throw std::runtime_error("Missing recorder arrival identity");
        }
        return {recorder, "windows:" + identifier,
            utf8(vendor.value ? vendor.value : L"") + " " +
                utf8(product.value ? product.value : L""),
            path, stamp};
    }
    throw std::runtime_error("Cannot map the recorder to its optical device");
}
}  // namespace

std::vector<WindowsRecorder> windows_recorders() {
    auto master = create<IDiscMaster2, MsftDiscMaster2>();
    LONG count;
    checked(master->get_Count(&count), "Discovering recorders");
    if (count < 0 || count > 256) {
        throw std::runtime_error("Invalid recorder count");
    }
    std::vector<WindowsRecorder> result;
    for (LONG i = 0; i < count; ++i) {
        BString id;
        checked(master->get_Item(i, &id.value), "Reading recorder identity");
        auto recorder = create<IDiscRecorder2, MsftDiscRecorder2>();
        checked(recorder->InitializeDiscRecorder(id.value), "Opening recorder");
        result.push_back(identify(recorder));
    }
    return result;
}

std::string media_generation(const WindowsRecorder& device) {
    // The class driver returns the count for CHECK_VERIFY on a read handle; it
    // answers CHECK_VERIFY2 without it. A read handle stops IMAPI taking
    // exclusive access, so this one closes before that.
    Handle handle(device.path, GENERIC_READ);
    ULONG count = 0;
    DWORD received = 0;
    wincheck(DeviceIoControl(handle.value, IOCTL_STORAGE_CHECK_VERIFY, nullptr, 0, &count,
                 sizeof(count), &received, nullptr),
        "Confirming inserted disc");
    if (received != sizeof(count)) {
        throw std::runtime_error("Missing media-change count");
    }
    return std::to_string(device.arrival) + ":" + std::to_string(count);
}
}  // namespace oac
