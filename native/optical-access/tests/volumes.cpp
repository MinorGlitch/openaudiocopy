#include "native.hpp"

#include <filesystem>
#include <iostream>
#include <unistd.h>

namespace oac::optical {
void require(bool condition, IOReturn code, const std::string& message) {
    if (!condition) {
        throw OpticalError(static_cast<std::uint32_t>(code), message);
    }
}
bool belongs_to(io_registry_entry_t, std::uint64_t) {
    throw std::runtime_error("Offline volume tests must not inspect IOKit");
}
}  // namespace oac::optical

int main() {
    using namespace oac::optical;
    try {
        unsigned checks{};
        const auto check = [&](bool condition, const char* message) {
            ++checks;
            if (!condition) {
                throw std::runtime_error(message);
            }
        };
        CFHandle<CFMutableDictionaryRef> properties(CFDictionaryCreateMutable(
            nullptr, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks));
        const std::int64_t length = 51744000;
        CFHandle<CFNumberRef> size(CFNumberCreate(nullptr, kCFNumberSInt64Type, &length));
        CFDictionarySetValue(properties.get(), CFSTR("Size"), size.get());
        CFDictionarySetValue(properties.get(), CFSTR("Whole"), kCFBooleanFalse);
        CFDictionarySetValue(properties.get(), CFSTR("Content"), CFSTR("CD_DA"));

        // Public IOMedia properties from an actual macOS CD. There is no Base
        // property: partition location is carried by the relative service path.
        const auto first =
            decode_volume(properties.get(), "/IOCDMedia/IOCDPartitionScheme/Untitled 1@1");
        check(first.size == 51744000 && !first.whole && first.content == "CD_DA",
            "Actual IOMedia properties without Base must decode");
        const auto second =
            decode_volume(properties.get(), "/IOCDMedia/IOCDPartitionScheme/Untitled 2@2");
        check(first != second, "Equal-size tracks must retain distinct partition locations");
        check(first == decode_volume(properties.get(), first.path),
            "Republished matching volume must retain its key");
        CFDictionarySetValue(properties.get(), CFSTR("Whole"), kCFBooleanTrue);
        check(first != decode_volume(properties.get(), first.path),
            "Whole media must remain distinct from a partition");
        CFDictionaryRemoveValue(properties.get(), CFSTR("Size"));
        bool rejected{};
        try {
            decode_volume(properties.get(), first.path);
        } catch (const OpticalError&) {
            rejected = true;
        }
        check(rejected, "Missing public size must be rejected");

        CFHandle<CFURLRef> standard(CFURLCreateWithFileSystemPath(
            nullptr, CFSTR("/Volumes/An Audio CD"), kCFURLPOSIXPathStyle, true));
        check(restore_mount_path(standard.get()) == nullptr,
            "A removed standard mount directory must be recreated by Disk Arbitration");
        char directory[] = "/tmp/oac-optical-mount-XXXXXX";
        check(mkdtemp(directory) != nullptr, "Custom mount fixture directory must be available");
        CFHandle<CFURLRef> custom(CFURLCreateFromFileSystemRepresentation(nullptr,
            reinterpret_cast<const UInt8*>(directory),
            static_cast<CFIndex>(std::char_traits<char>::length(directory)), true));
        check(restore_mount_path(custom.get()) == custom.get(),
            "An existing empty custom mount directory must be preserved");
        std::filesystem::remove(directory);
        rejected = false;
        try {
            restore_mount_path(custom.get());
        } catch (const OpticalError&) {
            rejected = true;
        }
        check(rejected, "A missing custom mount directory must not be recreated or guessed");
        std::cout << checks << " offline volume-property checks passed\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
