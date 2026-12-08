#include "macos_scsi.hpp"
#include <IOKit/IOKitLib.h>
#include <array>
#include <cstring>

namespace oac {
namespace {
// IOKit's COM-style methods take their own interface as an untyped pointer.
template <class Interface>
void* self(Interface** interface) {
    return static_cast<void*>(interface);
}

// One SCSI task, released however the command ends.
class Task {
    SCSITaskInterface** value_;

public:
    explicit Task(SCSITaskDeviceInterface** device)
        : value_((*device)->CreateSCSITask(self(device))) {
        if (!value_) {
            throw std::runtime_error("Cannot allocate a SCSI task");
        }
    }
    ~Task() { (*value_)->Release(self(value_)); }
    Task(const Task&) = delete;
    SCSITaskInterface** get() const { return value_; }
};

UInt8 transfer(mmc::Direction direction) {
    switch (direction) {
        case mmc::Direction::in:
            return kSCSIDataTransfer_FromTargetToInitiator;
        case mmc::Direction::out:
            return kSCSIDataTransfer_FromInitiatorToTarget;
        default:
            return kSCSIDataTransfer_NoDataTransfer;
    }
}
}  // namespace

MacTransport::MacTransport(std::uint64_t registry_id)
    : service_(
          IOServiceGetMatchingService(kIOMainPortDefault, IORegistryEntryIDMatching(registry_id))) {
    try {
        if (!service_) {
            throw std::runtime_error("Optical drive disconnected");
        }
        SInt32 score = 0;
        if (IOCreatePlugInInterfaceForService(service_, kIOMMCDeviceUserClientTypeID,
                kIOCFPlugInInterfaceID, &plugin_, &score) != kIOReturnSuccess ||
            !plugin_) {
            throw std::runtime_error("Cannot open the recorder's MMC interface");
        }
        if ((*plugin_)->QueryInterface(self(plugin_), CFUUIDGetUUIDBytes(kIOMMCDeviceInterfaceID),
                reinterpret_cast<LPVOID*>(&mmc_)) != S_OK ||
            !mmc_) {
            throw std::runtime_error("The recorder's MMC interface is unavailable");
        }
        device_ = (*mmc_)->GetSCSITaskDeviceInterface(self(mmc_));
        if (!device_) {
            throw std::runtime_error("The recorder's SCSI task interface is unavailable");
        }
        if ((*device_)->ObtainExclusiveAccess(self(device_)) != kIOReturnSuccess) {
            throw std::runtime_error("Another program is using the recorder");
        }
        exclusive_ = true;
    } catch (...) {
        dispose();
        throw;
    }
}

MacTransport::~MacTransport() {
    dispose();
}

void MacTransport::dispose() noexcept {
    if (exclusive_) {
        (*device_)->ReleaseExclusiveAccess(self(device_));
    }
    exclusive_ = false;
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
    if (service_) {
        IOObjectRelease(service_);
        service_ = IO_OBJECT_NULL;
    }
}

void MacTransport::execute(const mmc::Bytes& cdb, mmc::Direction direction, std::uint8_t* data,
    std::size_t size, std::chrono::milliseconds timeout, const char* operation) {
    Task owned(device_);
    auto** task = owned.get();
    std::array<UInt8, 16> command{};
    std::copy(cdb.begin(), cdb.end(), command.begin());
    SCSITaskSGElement element{static_cast<UInt64>(reinterpret_cast<std::uintptr_t>(data)),
        static_cast<IOByteCount>(size)};
    auto status = (*task)->SetCommandDescriptorBlock(
        self(task), command.data(), static_cast<UInt8>(cdb.size()));
    if (status == kIOReturnSuccess && size) {
        status =
            (*task)->SetScatterGatherEntries(self(task), &element, 1, size, transfer(direction));
    }
    if (status == kIOReturnSuccess) {
        status = (*task)->SetTimeoutDuration(self(task), static_cast<UInt32>(timeout.count()));
    }

    SCSI_Sense_Data sense{};
    SCSITaskStatus task_status = kSCSITaskStatus_No_Status;
    SCSIServiceResponse response = kSCSIServiceResponse_SERVICE_DELIVERY_OR_TARGET_FAILURE;
    UInt64 transferred = 0;
    if (status == kIOReturnSuccess) {
        status = (*task)->ExecuteTaskSync(self(task), &sense, &task_status, &transferred);
        if ((*task)->GetSCSIServiceResponse(self(task), &response) != kIOReturnSuccess) {
            response = kSCSIServiceResponse_SERVICE_DELIVERY_OR_TARGET_FAILURE;
        }
    }
    if (status == kIOReturnSuccess && response == kSCSIServiceResponse_TASK_COMPLETE) {
        if (task_status == kSCSITaskStatus_GOOD) {
            return;
        }
        if (task_status == kSCSITaskStatus_CHECK_CONDITION) {
            throw mmc::CommandError(operation,
                mmc::parse_sense(reinterpret_cast<const std::uint8_t*>(&sense), sizeof(sense)));
        }
    }
    throw std::runtime_error(std::string(operation) + ": the recorder did not answer");
}
}  // namespace oac
