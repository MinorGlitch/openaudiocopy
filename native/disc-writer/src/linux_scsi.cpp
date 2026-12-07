#include "linux_scsi.hpp"
#include <array>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <scsi/sg.h>
#include <sys/ioctl.h>
#include <system_error>
#include <unistd.h>

namespace oac {
namespace {
constexpr unsigned char check_condition = 0x02;
// SCSI status byte as SG_IO reports it, and driver/host results that mean
// the command never reached the drive.
constexpr int driver_sense = 0x08;
}  // namespace

LinuxTransport::LinuxTransport(const std::string& path, Access access)
    : fd_(open(path.c_str(), access == Access::exclusive ? O_RDWR | O_NONBLOCK | O_EXCL | O_CLOEXEC
                                                         : O_RDONLY | O_NONBLOCK | O_CLOEXEC)) {
    if (fd_ < 0) {
        if (errno == EBUSY) {
            throw std::runtime_error("Another program is using the recorder");
        }
        throw std::runtime_error(
            "Cannot open the recorder: " + std::system_category().message(errno));
    }
}

LinuxTransport::~LinuxTransport() {
    close(fd_);
}

void LinuxTransport::execute(const mmc::Bytes& cdb, mmc::Direction direction, std::uint8_t* data,
    std::size_t size, std::chrono::milliseconds timeout, const char* operation) {
    std::array<std::uint8_t, 64> sense{};
    sg_io_hdr_t request{};
    request.interface_id = 'S';
    request.cmd_len = static_cast<unsigned char>(cdb.size());
    request.cmdp = const_cast<unsigned char*>(cdb.data());
    request.dxfer_direction = direction == mmc::Direction::in    ? SG_DXFER_FROM_DEV
                              : direction == mmc::Direction::out ? SG_DXFER_TO_DEV
                                                                 : SG_DXFER_NONE;
    request.dxferp = size ? data : nullptr;
    request.dxfer_len = static_cast<unsigned int>(size);
    request.sbp = sense.data();
    request.mx_sb_len = static_cast<unsigned char>(sense.size());
    request.timeout = static_cast<unsigned int>(timeout.count());

    if (ioctl(fd_, SG_IO, &request) < 0) {
        throw std::runtime_error(
            std::string(operation) + ": " + std::system_category().message(errno));
    }
    if (request.status == check_condition || (request.driver_status & driver_sense)) {
        throw mmc::CommandError(operation, mmc::parse_sense(sense.data(), request.sb_len_wr));
    }
    if (request.host_status || request.driver_status || request.status) {
        throw std::runtime_error(std::string(operation) + ": the recorder did not answer");
    }
}
}  // namespace oac
