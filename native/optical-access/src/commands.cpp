#include "contract.hpp"
#include "native.hpp"

#include <algorithm>
#include <cstring>

namespace oac::optical {
namespace {

Reply nonexclusive(IOReturn status, SCSITaskStatus task, const SCSI_Sense_Data& sense,
    std::vector<std::uint8_t> data = {}) {
    const auto* first = reinterpret_cast<const std::uint8_t*>(&sense);
    return {static_cast<std::uint32_t>(status), kSCSIServiceResponse_TASK_COMPLETE,
        static_cast<std::uint32_t>(task), data.size(), {first, first + sizeof(sense)},
        std::move(data)};
}

// IOKit's COM-style methods take their own interface as an untyped pointer.
template <class Interface>
void* self(Interface** interface) {
    return static_cast<void*>(interface);
}

class Task {
public:
    explicit Task(SCSITaskDeviceInterface** device)
        : value_((*device)->CreateSCSITask(self(device))) {
        require(value_ != nullptr, kIOReturnNoResources, "Cannot allocate a SCSI task");
    }
    ~Task() { (*value_)->Release(self(value_)); }
    SCSITaskInterface** get() const { return value_; }

private:
    SCSITaskInterface** value_;
};

}  // namespace

void require(bool condition, IOReturn code, const std::string& message) {
    if (!condition) {
        throw OpticalError(static_cast<std::uint32_t>(code), message);
    }
}

void check_cancel(const Cancelled& cancelled) {
    require(!cancelled || !cancelled(), kIOReturnAborted, "Optical operation cancelled");
}

bool Reply::good() const {
    return io_return == static_cast<std::uint32_t>(kIOReturnSuccess) &&
           service_response == kSCSIServiceResponse_TASK_COMPLETE &&
           task_status == kSCSITaskStatus_GOOD;
}

bool Reply::media_changed() const {
    const bool delivery_lost =
        service_response == kSCSIServiceResponse_SERVICE_DELIVERY_OR_TARGET_FAILURE &&
        (task_status == kSCSITaskStatus_DeviceNotPresent ||
            task_status == kSCSITaskStatus_DeliveryFailure);
    return delivery_lost || changed_sense(sense, task_status) ||
           io_return == static_cast<std::uint32_t>(kIOReturnNoDevice) ||
           io_return == static_cast<std::uint32_t>(kIOReturnNotAttached) ||
           io_return == static_cast<std::uint32_t>(kIOReturnOffline) ||
           io_return == static_cast<std::uint32_t>(kIOReturnNoMedia);
}

std::uint64_t whole_media(io_service_t service) {
    io_iterator_t iterator{};
    const auto status = IORegistryEntryCreateIterator(
        service, kIOServicePlane, kIORegistryIterateRecursively, &iterator);
    require(status == kIOReturnSuccess, status, "Cannot inspect the optical media");
    IOHandle owned(iterator);
    std::uint64_t found = 0;
    while (const auto item = IOIteratorNext(iterator)) {
        IOHandle child(item);
        if (!IOObjectConformsTo(item, "IOCDMedia")) {
            continue;
        }
        CFHandle<CFTypeRef> whole(
            IORegistryEntryCreateCFProperty(item, CFSTR("Whole"), nullptr, 0));
        if (!whole || !CFEqual(whole.get(), kCFBooleanTrue)) {
            continue;
        }
        std::uint64_t value{};
        require(IORegistryEntryGetRegistryEntryID(item, &value) == kIOReturnSuccess && !found,
            kIOReturnError, "Optical media identity is ambiguous");
        found = value;
    }
    return found;
}

bool belongs_to(io_registry_entry_t entry, std::uint64_t registry_id) {
    IOObjectRetain(entry);
    for (unsigned depth = 0; entry && depth != 64; ++depth) {
        IOHandle current(entry);
        std::uint64_t value{};
        if (IORegistryEntryGetRegistryEntryID(entry, &value) == kIOReturnSuccess &&
            value == registry_id) {
            return true;
        }
        io_registry_entry_t parent{};
        if (IORegistryEntryGetParentEntry(entry, kIOServicePlane, &parent) != kIOReturnSuccess) {
            return false;
        }
        entry = parent;
    }
    if (entry) {
        IOObjectRelease(entry);
    }
    return false;
}

CommandPort::CommandPort(std::uint64_t registry_id)
    : registry_id_(registry_id), service_(IOServiceGetMatchingService(
                                     kIOMainPortDefault, IORegistryEntryIDMatching(registry_id))) {
    require(registry_id != 0 && service_.get(), kIOReturnNoDevice, "Optical drive disconnected");
    try {
        SInt32 score{};
        auto status = IOCreatePlugInInterfaceForService(
            service_.get(), kIOMMCDeviceUserClientTypeID, kIOCFPlugInInterfaceID, &plugin_, &score);
        require(
            status == kIOReturnSuccess && plugin_, status, "Cannot open the MMC device interface");
        const auto queried = (*plugin_)->QueryInterface(self(plugin_),
            CFUUIDGetUUIDBytes(kIOMMCDeviceInterfaceID), reinterpret_cast<LPVOID*>(&mmc_));
        require(
            queried == S_OK && mmc_, kIOReturnUnsupported, "MMC device interface is unavailable");
        device_ = (*mmc_)->GetSCSITaskDeviceInterface(self(mmc_));
        require(device_ != nullptr, kIOReturnUnsupported, "SCSI task interface is unavailable");
    } catch (...) {
        dispose();
        throw;
    }
}

CommandPort::~CommandPort() noexcept {
    dispose();
}
void CommandPort::close() noexcept {
    dispose();
}

void CommandPort::dispose() noexcept {
    if (exclusive_) {
        release();
    }
    if (device_) {
        (*device_)->Release(self(device_));
        device_ = nullptr;
    }
    if (mmc_) {
        (*mmc_)->Release(self(mmc_));
        mmc_ = nullptr;
    }
    if (plugin_) {
        IODestroyPlugInInterface(plugin_);
        plugin_ = nullptr;
    }
    exclusive_ = false;
}

bool CommandPort::active() const {
    IOHandle current(
        IOServiceGetMatchingService(kIOMainPortDefault, IORegistryEntryIDMatching(registry_id_)));
    return current.get() != IO_OBJECT_NULL;
}

void CommandPort::obtain() {
    require(!exclusive_ && active(), kIOReturnNoDevice, "Optical drive disconnected");
    const auto status = (*device_)->ObtainExclusiveAccess(self(device_));
    require(status == kIOReturnSuccess, status, "Cannot obtain exclusive optical access");
    exclusive_ = true;
}

IOReturn CommandPort::release() noexcept {
    if (!exclusive_) {
        return kIOReturnSuccess;
    }
    const auto status = (*device_)->ReleaseExclusiveAccess(self(device_));
    if (status == kIOReturnSuccess) {
        exclusive_ = false;
    }
    return status;
}

Reply CommandPort::command(
    std::span<const std::uint8_t> cdb, std::size_t capacity, std::uint32_t timeout_ms) {
    validate_command(cdb, capacity, timeout_ms);
    require(exclusive_, kIOReturnNotOpen, "The optical device is not owned");
    Task owned(device_);
    auto** task = owned.get();
    std::array<UInt8, 16> command_bytes{};
    std::copy(cdb.begin(), cdb.end(), command_bytes.begin());
    std::vector<std::uint8_t> data(capacity);
    // validate_command bounds capacity to 16 MiB; IOByteCount is 32-bit on Intel.
    SCSITaskSGElement sg{static_cast<UInt64>(reinterpret_cast<std::uintptr_t>(data.data())),
        static_cast<IOByteCount>(capacity)};
    auto status = (*task)->SetCommandDescriptorBlock(
        self(task), command_bytes.data(), static_cast<UInt8>(cdb.size()));
    if (status == kIOReturnSuccess && capacity) {
        status = (*task)->SetScatterGatherEntries(
            self(task), &sg, 1, capacity, kSCSIDataTransfer_FromTargetToInitiator);
    }
    if (status == kIOReturnSuccess) {
        status = (*task)->SetTimeoutDuration(self(task), timeout_ms);
    }

    SCSI_Sense_Data sense{};
    SCSITaskStatus task_status = kSCSITaskStatus_No_Status;
    SCSIServiceResponse response = kSCSIServiceResponse_SERVICE_DELIVERY_OR_TARGET_FAILURE;
    UInt64 transferred{};
    if (status == kIOReturnSuccess) {
        // This returns before Task or its buffer can be destroyed. A timeout is
        // a requested transport bound, not permission to abandon an active task.
        status = (*task)->ExecuteTaskSync(self(task), &sense, &task_status, &transferred);
        const auto query = (*task)->GetSCSIServiceResponse(self(task), &response);
        if (status == kIOReturnSuccess && query != kIOReturnSuccess) {
            status = query;
        }
    }
    data.resize(static_cast<std::size_t>(std::min<UInt64>(transferred, capacity)));
    const auto* first = reinterpret_cast<const std::uint8_t*>(&sense);
    return {static_cast<std::uint32_t>(status), static_cast<std::uint32_t>(response),
        static_cast<std::uint32_t>(task_status), transferred, {first, first + sizeof(sense)},
        std::move(data)};
}

void CommandPort::check_reply(const Reply& result, const char* operation) {
    if (result.media_changed()) {
        throw OpticalError(
            static_cast<std::uint32_t>(kIOReturnNoMedia), "CD was removed, replaced or reset");
    }
    require(result.good(),
        result.io_return ? static_cast<IOReturn>(result.io_return) : kIOReturnIOError,
        std::string("Cannot ") + operation);
}

void CommandPort::guard() {
    require(active(), kIOReturnNoDevice, "Optical drive disconnected");
    if (exclusive_) {
        const std::array<std::uint8_t, 6> tur{};
        const auto ready = command(tur, 0, 10000);
        check_reply(ready, "confirm CD readiness");
        const std::array<std::uint8_t, 10> mode{0x5a, 8, 0x2a, 0, 0, 0, 0, 2, 0, 0};
        const auto result = command(mode, 512, 10000);
        check_reply(result, "read the removal-lock state");
        require(result.transferred <= 512 && locked_mode(result.data), kIOReturnNotPermitted,
            "Continuous CD removal protection could not be confirmed");
        return;
    }
    SCSITaskStatus status = kSCSITaskStatus_No_Status;
    SCSI_Sense_Data sense{};
    const auto ready = (*mmc_)->TestUnitReady(self(mmc_), &status, &sense);
    check_reply(nonexclusive(ready, status, sense), "confirm CD readiness");
    std::vector<std::uint8_t> data(512);
    status = kSCSITaskStatus_No_Status;
    sense = {};
    const auto result = (*mmc_)->ModeSense10(
        self(mmc_), 0, 1, 0, 0x2a, data.data(), static_cast<UInt16>(data.size()), &status, &sense);
    check_reply(nonexclusive(result, status, sense), "read the removal-lock state");
    require(locked_mode(data), kIOReturnNotPermitted,
        "Continuous CD removal protection could not be confirmed");
}

std::vector<std::uint8_t> CommandPort::toc() {
    std::vector<std::uint8_t> data(4096);
    if (exclusive_) {
        const std::array<std::uint8_t, 10> cdb{0x43, 2, 2, 0, 0, 0, 0, 16, 0, 0};
        auto result = command(cdb, data.size(), 10000);
        check_reply(result, "read the CD table of contents");
        require(result.transferred <= data.size(), kIOReturnOverrun,
            "CD TOC exceeded its receive buffer");
        return toc_bytes(result.data);
    }
    SCSITaskStatus status = kSCSITaskStatus_No_Status;
    SCSI_Sense_Data sense{};
    const auto result = (*mmc_)->ReadTableOfContents(
        self(mmc_), 1, 2, 0, data.data(), static_cast<UInt16>(data.size()), &status, &sense);
    check_reply(nonexclusive(result, status, sense), "read the CD table of contents");
    return toc_bytes(data);
}

}  // namespace oac::optical
