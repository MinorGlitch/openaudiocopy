#pragma once
// MMC commands on macOS through the drive's exclusive SCSI task interface.
// The reading side has its own port in the optical-access package; the two
// are separate packages and processes, so each owns its small transport.
#include "mmc.hpp"
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/scsi/SCSITaskLib.h>

namespace oac {
class MacTransport final : public mmc::Transport {
    io_service_t service_ = IO_OBJECT_NULL;
    IOCFPlugInInterface** plugin_ = nullptr;
    MMCDeviceInterface** mmc_ = nullptr;
    SCSITaskDeviceInterface** device_ = nullptr;
    bool exclusive_ = false;
    void dispose() noexcept;
public:
    // Takes the drive exclusively; DiscRecording and mounted volumes must not
    // hold it.
    explicit MacTransport(std::uint64_t registry_id);
    ~MacTransport() override;
    MacTransport(const MacTransport&) = delete;
    MacTransport& operator=(const MacTransport&) = delete;
    void execute(const mmc::Bytes& cdb, mmc::Direction direction, std::uint8_t* data,
                 std::size_t size, std::chrono::milliseconds timeout,
                 const char* operation) override;
};
} // namespace oac
