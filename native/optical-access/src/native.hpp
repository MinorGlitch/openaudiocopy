#pragma once

#include "optical.hpp"

#include <CoreFoundation/CoreFoundation.h>
#include <DiskArbitration/DiskArbitration.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/scsi/SCSITaskLib.h>

#include <array>
#include <utility>

namespace oac::optical {

template <class T>
class CFHandle {
public:
    CFHandle() = default;
    explicit CFHandle(T value) : value_(value) {}
    ~CFHandle() {
        if (value_) {
            CFRelease(value_);
        }
    }
    CFHandle(const CFHandle&) = delete;
    CFHandle& operator=(const CFHandle&) = delete;
    CFHandle(CFHandle&& other) noexcept : value_(std::exchange(other.value_, nullptr)) {}
    CFHandle& operator=(CFHandle&& other) noexcept {
        if (this != &other) {
            if (value_) {
                CFRelease(value_);
            }
            value_ = std::exchange(other.value_, nullptr);
        }
        return *this;
    }
    T get() const { return value_; }
    explicit operator bool() const { return value_ != nullptr; }

private:
    T value_{};
};

class IOHandle {
public:
    explicit IOHandle(io_object_t value = IO_OBJECT_NULL) : value_(value) {}
    ~IOHandle() {
        if (value_) {
            IOObjectRelease(value_);
        }
    }
    IOHandle(const IOHandle&) = delete;
    IOHandle& operator=(const IOHandle&) = delete;
    IOHandle(IOHandle&& other) noexcept : value_(std::exchange(other.value_, IO_OBJECT_NULL)) {}
    io_object_t get() const { return value_; }

private:
    io_object_t value_;
};

std::uint64_t whole_media(io_service_t service);
bool belongs_to(io_registry_entry_t entry, std::uint64_t registry_id);
void check_cancel(const Cancelled& cancelled);
void require(bool condition, IOReturn code, const std::string& message);

class CommandPort {
public:
    explicit CommandPort(std::uint64_t registry_id);
    ~CommandPort() noexcept;
    io_service_t service() const { return service_.get(); }
    bool active() const;
    bool exclusive() const { return exclusive_; }
    void obtain();
    IOReturn release() noexcept;
    void close() noexcept;
    Reply command(
        std::span<const std::uint8_t> cdb, std::size_t capacity, std::uint32_t timeout_ms);
    void guard();
    std::vector<std::uint8_t> toc();

private:
    std::uint64_t registry_id_;
    IOHandle service_;
    IOCFPlugInInterface** plugin_{};
    MMCDeviceInterface** mmc_{};
    SCSITaskDeviceInterface** device_{};
    bool exclusive_{};
    void dispose() noexcept;
    void check_reply(const Reply& result, const char* operation);
};

struct VolumeKey {
    std::string path;
    std::uint64_t size{};
    bool whole{};
    std::string content;
    bool operator==(const VolumeKey&) const = default;
};

VolumeKey decode_volume(CFDictionaryRef properties, const std::string& relative_path);
VolumeKey volume_key(io_registry_entry_t media, std::uint64_t registry_id);
CFURLRef restore_mount_path(CFURLRef original);

class MountSession {
public:
    MountSession(std::uint64_t registry_id, io_service_t service, const std::string& bsd_name);
    ~MountSession() noexcept;
    MountSession(const MountSession&) = delete;
    MountSession& operator=(const MountSession&) = delete;
    void unmount(const Cancelled& cancelled);
    void restore(io_service_t service);
    void drain();
    bool settled() const;
    void finish() noexcept;

private:
    struct State;
    std::shared_ptr<State> state_;
};

}  // namespace oac::optical
