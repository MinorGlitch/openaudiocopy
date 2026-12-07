#include "linux_device.hpp"
#include <climits>
#include <fcntl.h>
#include <filesystem>
#include <linux/cdrom.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace oac::linux_device {
namespace {
struct Descriptor {
    int fd;
    explicit Descriptor(const std::string& path)
        : fd(open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC)) {
        if (fd < 0) {
            throw std::runtime_error("Cannot inspect recorder media");
        }
    }
    ~Descriptor() { close(fd); }
    Descriptor(const Descriptor&) = delete;
};

// The kernel's media-event count and the time of the last change (Linux 5.16).
constexpr unsigned long media_change_time = 0x5396;
constexpr unsigned long disk_sequence = _IOR(0x12, 128, std::uint64_t);
}  // namespace

std::string identity(const std::string& path) {
    auto name = std::filesystem::path(path).filename();
    auto location = std::filesystem::canonical(std::filesystem::path("/sys/class/block") / name);
    std::ifstream type(location / "device/type");
    int value = -1;
    type >> value;
    // SCSI peripheral type 5: a CD/DVD drive.
    if (value != 5) {
        throw std::runtime_error("The selected device is not an optical drive");
    }
    return "linux:" + location.string();
}

std::string path(const std::string& id) {
    if (id.rfind("linux:/sys/devices/", 0) != 0) {
        throw std::runtime_error("Invalid recorder identity");
    }
    auto node = "/dev/" + std::filesystem::path(id.substr(6)).filename().string();
    if (identity(node) != id) {
        throw std::runtime_error("The optical drive was replaced");
    }
    struct stat status{};
    if (stat(node.c_str(), &status) || !S_ISBLK(status.st_mode)) {
        throw std::runtime_error("The recorder device is unavailable");
    }
    return node;
}

std::string generation(const std::string& path) {
    Descriptor fd(path);
    // Same non-consuming media identity used by our Linux reading adapter.
    struct {
        std::int64_t timestamp;
        std::uint64_t flags;
    } timed{};
    std::uint64_t sequence = 0;
    if (ioctl(fd.fd, CDROM_DRIVE_STATUS, CDSL_CURRENT) != CDS_DISC_OK ||
        ioctl(fd.fd, media_change_time, &timed) < 0 || ioctl(fd.fd, disk_sequence, &sequence) < 0 ||
        !sequence) {
        throw std::runtime_error(
            "Cannot confirm the inserted disc; Linux 5.16 or newer is required");
    }
    return std::to_string(sequence) + ":" + std::to_string(timed.timestamp);
}
}  // namespace oac::linux_device
