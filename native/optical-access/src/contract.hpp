#pragma once

#include <cstdint>
#include <span>
#include <stdexcept>
#include <vector>

namespace oac::optical {

inline bool changed_sense(std::span<const std::uint8_t> sense, unsigned status) {
    if (status != 2 || sense.size() < 4) {
        return false;
    }
    const auto format = sense[0] & 0x7f;
    unsigned key, asc;
    if (format == 0x70 || format == 0x71) {
        if (sense.size() < 14) {
            return false;
        }
        key = sense[2] & 0x0f;
        asc = sense[12];
    } else if (format == 0x72 || format == 0x73) {
        key = sense[1] & 0x0f;
        asc = sense[2];
    } else {
        return false;
    }
    return key == 6 || (key == 2 && asc == 0x3a);
}

inline bool locked_mode(std::span<const std::uint8_t> data) {
    if (data.size() < 8) {
        return false;
    }
    const auto size = (static_cast<std::size_t>(data[0]) << 8 | data[1]) + 2;
    if (size < 8 || size > data.size()) {
        return false;
    }
    auto offset = 8 + (static_cast<std::size_t>(data[6]) << 8 | data[7]);
    while (offset + 2 <= size) {
        const bool subpage = (data[offset] & 0x40) != 0;
        const std::size_t header = subpage ? 4 : 2;
        if (offset + header > size) {
            return false;
        }
        const auto length =
            subpage ? (static_cast<std::size_t>(data[offset + 2]) << 8 | data[offset + 3])
                    : static_cast<std::size_t>(data[offset + 1]);
        if (offset + header + length > size) {
            return false;
        }
        if (!subpage && (data[offset] & 0x3f) == 0x2a) {
            return header + length >= 7 && (data[offset + 6] & 3) == 3;
        }
        offset += header + length;
    }
    return false;
}

inline std::vector<std::uint8_t> toc_bytes(std::span<const std::uint8_t> data) {
    if (data.size() < 4) {
        throw std::invalid_argument("Missing full TOC header");
    }
    const auto size = (static_cast<std::size_t>(data[0]) << 8 | data[1]) + 2;
    if (size < 4 || size > data.size() || (size - 4) % 11 != 0) {
        throw std::invalid_argument("Invalid full TOC length");
    }
    return {data.begin(), data.begin() + static_cast<std::ptrdiff_t>(size)};
}

inline void validate_command(
    std::span<const std::uint8_t> cdb, std::size_t capacity, std::uint32_t timeout) {
    if (cdb.size() != 6 && cdb.size() != 10 && cdb.size() != 12 && cdb.size() != 16) {
        throw std::invalid_argument("SCSI command must contain 6, 10, 12 or 16 bytes");
    }
    if (capacity > std::size_t{16} * 1024 * 1024 || timeout == 0 || timeout > 600000) {
        throw std::invalid_argument("Invalid SCSI transfer size or command timeout");
    }
    // The ownership lock is required until the kernel has republished this disc.
    if (cdb[0] == 0x1e || cdb[0] == 0x1b) {
        throw std::invalid_argument("Tray and removal-lock commands belong to ownership cleanup");
    }
}

}  // namespace oac::optical
