#pragma once
#include <CoreFoundation/CoreFoundation.h>
#include <stdexcept>
#include <string>

namespace oac {
template <class T>
class CF {
    T value_;

public:
    explicit CF(T value) : value_(value) {
        if (!value) {
            throw std::runtime_error("DiscRecording returned no object");
        }
    }
    ~CF() {
        if (value_) {
            CFRelease(value_);
        }
    }
    CF(const CF&) = delete;
    CF& operator=(const CF&) = delete;
    CF(CF&& other) noexcept : value_(other.value_) { other.value_ = nullptr; }
    // Implicit on purpose: a handle passes straight to CoreFoundation and
    // DiscRecording calls, which take the bare reference.
    operator T() const { return value_; }  // NOLINT(misc-explicit-constructor)
    T get() const { return value_; }
};

inline CF<CFStringRef> string(const std::string& value) {
    return CF<CFStringRef>(
        CFStringCreateWithBytes(nullptr, reinterpret_cast<const UInt8*>(value.data()),
            static_cast<CFIndex>(value.size()), kCFStringEncodingUTF8, false));
}

inline std::string utf8(CFTypeRef value) {
    if (!value || CFGetTypeID(value) != CFStringGetTypeID()) {
        return {};
    }
    auto s = static_cast<CFStringRef>(value);
    std::string result(static_cast<std::size_t>(CFStringGetMaximumSizeForEncoding(
                           CFStringGetLength(s), kCFStringEncodingUTF8)) +
                           1,
        '\0');
    if (!CFStringGetCString(
            s, result.data(), static_cast<CFIndex>(result.size()), kCFStringEncodingUTF8)) {
        throw std::runtime_error("Invalid recorder string");
    }
    result.resize(std::char_traits<char>::length(result.c_str()));
    return result;
}

inline CFTypeRef get(CFDictionaryRef object, CFStringRef key) {
    return object ? CFDictionaryGetValue(object, key) : nullptr;
}
inline CFDictionaryRef dictionary(CFTypeRef value) {
    if (!value || CFGetTypeID(value) != CFDictionaryGetTypeID()) {
        return nullptr;
    }
    return static_cast<CFDictionaryRef>(value);
}
inline bool yes(CFDictionaryRef object, CFStringRef key) {
    auto value = get(object, key);
    return value && CFEqual(value, kCFBooleanTrue);
}
inline double numeric(CFTypeRef value, double fallback = 0) {
    double result;
    if (!value || CFGetTypeID(value) != CFNumberGetTypeID() ||
        !CFNumberGetValue(static_cast<CFNumberRef>(value), kCFNumberDoubleType, &result)) {
        return fallback;
    }
    return result;
}
inline CF<CFNumberRef> number(std::int64_t value) {
    return CF<CFNumberRef>(CFNumberCreate(nullptr, kCFNumberSInt64Type, &value));
}
inline CF<CFMutableDictionaryRef> properties() {
    return CF<CFMutableDictionaryRef>(CFDictionaryCreateMutable(
        nullptr, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks));
}
inline void set_number(CFMutableDictionaryRef p, CFStringRef key, std::int64_t value) {
    auto n = number(value);
    CFDictionarySetValue(p, key, n);
}
inline void set_data(CFMutableDictionaryRef p, CFStringRef key, const std::string& value) {
    if (value.empty()) {
        return;
    }
    CF<CFDataRef> data(CFDataCreate(
        nullptr, reinterpret_cast<const UInt8*>(value.data()), static_cast<CFIndex>(value.size())));
    CFDictionarySetValue(p, key, data);
}
inline void status_check(OSStatus status, const char* operation) {
    if (status) {
        throw std::runtime_error(
            std::string(operation) + " failed (" + std::to_string(status) + ")");
    }
}
}  // namespace oac
