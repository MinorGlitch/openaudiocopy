#include "kernels.hpp"

#include "field.hpp"
#include "samples.hpp"

#include <array>
#include <stdexcept>

namespace oac {
namespace {

constexpr std::size_t maximum_lanes = 11760;
constexpr std::size_t maximum_count = 16;

struct Products {
    std::array<std::array<std::uint16_t, 256>, maximum_count> low{};
    std::array<std::array<std::uint16_t, 256>, maximum_count> high{};

    Products() {
        for (std::size_t index = 0; index < maximum_count; ++index) {
            for (std::uint32_t value = 0; value < 256; ++value) {
                const auto factor = static_cast<std::uint16_t>(1u << index);
                low[index][value] =
                    gf16::field().multiply(static_cast<std::uint16_t>(value), factor);
                high[index][value] =
                    gf16::field().multiply(static_cast<std::uint16_t>(value << 8), factor);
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
            const unsigned value = plane[lane];
            const unsigned word = word_at(pcm.data() + lane * 2);
            plane[lane] =
                static_cast<std::uint16_t>(unsigned{table.low[index][value & 0xffU]} ^
                                           unsigned{table.high[index][value >> 8U]} ^ word);
        }
    }
}

std::vector<std::uint16_t> Syndromes::snapshot() const {
    const std::lock_guard lock(mutex_);
    return values_;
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
