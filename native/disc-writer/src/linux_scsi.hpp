#pragma once
// MMC commands on Linux through the SG_IO interface of the drive's /dev node.
#include "mmc.hpp"

namespace oac {
class LinuxTransport final : public mmc::Transport {
    int fd_;
public:
    // Exclusive access refuses a drive another program has open, as libburn's
    // does; reading the disc's facts needs neither write access nor that.
    enum class Access { inspect, exclusive };
    LinuxTransport(const std::string& path, Access access);
    ~LinuxTransport() override;
    LinuxTransport(const LinuxTransport&) = delete;
    LinuxTransport& operator=(const LinuxTransport&) = delete;
    void execute(const mmc::Bytes& cdb, mmc::Direction direction, std::uint8_t* data,
                 std::size_t size, std::chrono::milliseconds timeout,
                 const char* operation) override;
};
} // namespace oac
