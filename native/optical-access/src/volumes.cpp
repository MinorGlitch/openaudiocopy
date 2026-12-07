#include "native.hpp"

#include <filesystem>
#include <limits.h>

namespace oac::optical {
namespace {
std::string registry_path(io_registry_entry_t entry) {
    io_string_t path{};
    const auto status = IORegistryEntryGetPath(entry, kIOServicePlane, path);
    require(status == kIOReturnSuccess, status, "Cannot read optical volume location");
    return path;
}
}  // namespace

VolumeKey decode_volume(CFDictionaryRef properties, const std::string& relative_path) {
    require(properties && !relative_path.empty() && relative_path.front() == '/',
        kIOReturnBadArgument, "Missing relative optical volume location");
    const auto size = static_cast<CFNumberRef>(CFDictionaryGetValue(properties, CFSTR("Size")));
    const auto whole = static_cast<CFBooleanRef>(CFDictionaryGetValue(properties, CFSTR("Whole")));
    std::int64_t length{};
    require(size && CFGetTypeID(size) == CFNumberGetTypeID() &&
                CFNumberGetValue(size, kCFNumberSInt64Type, &length) && length >= 0 && whole &&
                CFGetTypeID(whole) == CFBooleanGetTypeID(),
        kIOReturnError, "Missing optical volume size or whole-media property");

    VolumeKey result;
    result.path = relative_path;
    result.size = static_cast<std::uint64_t>(length);
    result.whole = CFBooleanGetValue(whole);
    const auto content =
        static_cast<CFStringRef>(CFDictionaryGetValue(properties, CFSTR("Content")));
    if (content) {
        std::array<char, 256> text{};
        require(CFGetTypeID(content) == CFStringGetTypeID() &&
                    CFStringGetCString(content, text.data(), static_cast<CFIndex>(text.size()),
                        kCFStringEncodingUTF8),
            kIOReturnError, "Invalid optical volume content type");
        result.content = text.data();
    }
    return result;
}

VolumeKey volume_key(io_registry_entry_t media, std::uint64_t registry_id) {
    IOHandle drive(
        IOServiceGetMatchingService(kIOMainPortDefault, IORegistryEntryIDMatching(registry_id)));
    require(drive.get() && belongs_to(media, registry_id), kIOReturnNoMedia,
        "Optical volume no longer belongs to the original drive");
    const auto parent = registry_path(drive.get()) + "/";
    const auto child = registry_path(media);
    require(child.starts_with(parent), kIOReturnNoMedia,
        "Optical volume is outside its physical drive");

    CFMutableDictionaryRef properties{};
    const auto status = IORegistryEntryCreateCFProperties(media, &properties, nullptr, 0);
    CFHandle<CFMutableDictionaryRef> owned(properties);
    require(status == kIOReturnSuccess && owned, status, "Cannot read optical volume properties");
    // Base belongs to IOMedia's kernel object, not its public registry keys.
    // The relative service path identifies partitions without BSD names or IDs
    // that can change when the kernel republishes the same CD.
    return decode_volume(properties, child.substr(parent.size() - 1));
}

CFURLRef restore_mount_path(CFURLRef original) {
    std::array<UInt8, PATH_MAX> buffer{};
    require(
        original && CFURLGetFileSystemRepresentation(original, true, buffer.data(), buffer.size()),
        kIOReturnBadArgument, "Invalid previous optical mount path");
    const std::filesystem::path path(reinterpret_cast<const char*>(buffer.data()));
    // Disk Arbitration removes its standard directory when unmounting, and
    // creates a replacement only for a NULL/default mount-path request.
    if (path.lexically_normal().parent_path() == "/Volumes") {
        return nullptr;
    }

    std::error_code error;
    const auto status = std::filesystem::symlink_status(path, error);
    require(!error && std::filesystem::is_directory(status) &&
                std::filesystem::is_empty(path, error) && !error,
        kIOReturnNotPermitted,
        "Previous custom optical mount directory is unavailable or not empty");
    return original;
}

}  // namespace oac::optical
