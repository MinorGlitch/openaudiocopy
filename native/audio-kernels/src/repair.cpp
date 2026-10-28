#include "kernels.hpp"

#include <array>
#include <stdexcept>

namespace oac {
namespace {

constexpr unsigned order = 65535;

struct Field {
    std::array<std::uint16_t, order * 2> exponents{};
    std::array<std::uint16_t, order + 1> logarithms{};

    Field() {
        unsigned value = 1;
        for (unsigned index = 0; index < order; ++index) {
            exponents[index] = exponents[index + order] = static_cast<std::uint16_t>(value);
            logarithms[value] = static_cast<std::uint16_t>(index);
            value <<= 1;
            if ((value & 0x10000) != 0) {
                value ^= 0x1100b;
            }
        }
    }

    std::uint16_t multiply(std::uint16_t left, std::uint16_t right) const {
        if (left == 0 || right == 0) {
            return 0;
        }
        return exponents[unsigned(logarithms[left]) + logarithms[right]];
    }

    std::uint16_t divide(std::uint16_t left, std::uint16_t right) const {
        if (right == 0) {
            throw std::invalid_argument("Zero divisor in recovery recurrence");
        }
        if (left == 0) {
            return 0;
        }
        return exponents[(unsigned(logarithms[left]) + order - logarithms[right]) % order];
    }
};

const Field& field() {
    static const Field result;
    return result;
}

}  // namespace

std::vector<std::uint16_t> locator(std::span<const std::uint16_t> syndrome) {
    if (syndrome.size() > 16) {
        throw std::invalid_argument("Recovery locator supports at most 16 syndromes");
    }
    const auto& arithmetic = field();
    std::vector<std::uint16_t> current{1}, previous{1};
    std::size_t degree = 0, distance = 1;
    std::uint16_t last = 1;
    for (std::size_t step = 0; step < syndrome.size(); ++step) {
        auto discrepancy = syndrome[step];
        for (std::size_t index = 1; index <= degree; ++index) {
            discrepancy ^= arithmetic.multiply(current[index], syndrome[step - index]);
        }
        if (discrepancy == 0) {
            ++distance;
            continue;
        }
        const auto saved = current;
        const auto scale = arithmetic.divide(discrepancy, last);
        if (current.size() < previous.size() + distance) {
            current.resize(previous.size() + distance);
        }
        for (std::size_t index = 0; index < previous.size(); ++index) {
            current[index + distance] ^= arithmetic.multiply(scale, previous[index]);
        }
        if (2 * degree <= step) {
            degree = step + 1 - degree;
            previous = saved;
            last = discrepancy;
            distance = 1;
        } else {
            ++distance;
        }
    }
    while (current.size() > 1 && current.back() == 0) {
        current.pop_back();
    }
    return current;
}

std::vector<std::uint16_t> shift_syndrome(
    std::span<const std::uint16_t> values, std::uint16_t first, std::uint16_t last,
    std::span<const std::array<std::uint16_t, 3>> powers, bool forward) {
    if (values.size() > 16 || values.size() != powers.size()) {
        throw std::invalid_argument("Invalid boundary syndrome dimensions");
    }
    const auto& arithmetic = field();
    std::vector<std::uint16_t> result(values.size());
    for (std::size_t index = 0; index < values.size(); ++index) {
        const auto lead = arithmetic.multiply(first, powers[index][2]);
        if (forward) {
            result[index] = static_cast<std::uint16_t>(arithmetic.multiply(
                static_cast<std::uint16_t>(values[index] ^ lead), powers[index][0]) ^ last);
        } else {
            result[index] = static_cast<std::uint16_t>(arithmetic.multiply(
                static_cast<std::uint16_t>(values[index] ^ last), powers[index][1]) ^ lead);
        }
    }
    return result;
}

}  // namespace oac
