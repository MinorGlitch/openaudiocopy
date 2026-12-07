#pragma once
// A Linux optical drive: its stable identity and the inserted disc's.
#include "writer.hpp"

namespace oac::linux_device {
// "linux:" and the drive's sysfs device path.
std::string identity(const std::string& path);
// The /dev node of a recorder identity, checked against the drive found there.
std::string path(const std::string& identity);
// The inserted disc's insertion count and time, which change when it does.
std::string generation(const std::string& path);
}  // namespace oac::linux_device
