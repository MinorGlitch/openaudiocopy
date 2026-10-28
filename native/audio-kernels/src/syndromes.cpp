#include "kernels.hpp"

#include <array>
#include <stdexcept>

namespace oac {
namespace {

constexpr std::size_t maximum_lanes = 11760;
constexpr std::size_t maximum_count = 16;

std::uint16_t multiply(std::uint32_t left, std::uint32_t right) {
    std::uint32_t result = 0;
    while (right != 0) {
        if ((right & 1) != 0) {
            result ^= left;
        }
        right >>= 1;
        left <<= 1;
        if ((left & 0x10000) != 0) {
            left ^= 0x1100b;
        }
    }
    return static_cast<std::uint16_t>(result);
}

struct Products {
    std::array<std::array<std::uint16_t, 256>, maximum_count> low{};
    std::array<std::array<std::uint16_t, 256>, maximum_count> high{};

    Products() {
        for (std::size_t index = 0; index < maximum_count; ++index) {
            for (std::uint32_t value = 0; value < 256; ++value) {
                const auto factor = std::uint32_t{1} << index;
                low[index][value] = multiply(value, factor);
                high[index][value] = multiply(value << 8, factor);
            }
        }
    }
};

const Products& products() {
    static const Products table;
    return table;
}

}  // namespace

Syndromes::Syndromes(std::size_t lanes, std::size_t count) : lanes_(lanes), count_(count) {
    if (lanes == 0 || lanes > maximum_lanes || count > maximum_count) {
        throw std::invalid_argument("Invalid CTDB syndrome geometry");
    }
    values_.resize(lanes * count);
}

void Syndromes::update(Bytes pcm) {
    if (pcm.size() != lanes_ * 2) {
        throw std::invalid_argument("CTDB syndrome update requires one complete block");
    }
    const auto& table = products();
    const std::lock_guard lock(mutex_);
    for (std::size_t index = 0; index < count_; ++index) {
        auto* plane = values_.data() + index * lanes_;
        for (std::size_t lane = 0; lane < lanes_; ++lane) {
            const auto value = plane[lane];
            const auto word = std::uint16_t(pcm[lane * 2]) |
                              (std::uint16_t(pcm[lane * 2 + 1]) << 8);
            plane[lane] = static_cast<std::uint16_t>(
                table.low[index][value & 0xff] ^ table.high[index][value >> 8] ^ word);
        }
    }
}

std::vector<std::uint16_t> Syndromes::column(std::size_t lane) const {
    if (lane >= lanes_) {
        throw std::invalid_argument("Invalid CTDB word lane");
    }
    const std::lock_guard lock(mutex_);
    std::vector<std::uint16_t> result(count_);
    for (std::size_t index = 0; index < count_; ++index) {
        result[index] = values_[index * lanes_ + lane];
    }
    return result;
}

}  // namespace oac
