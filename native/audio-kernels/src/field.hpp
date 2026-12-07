#pragma once

// GF(2^16) arithmetic shared by the CTDB syndrome and repair kernels. CTDB uses
// the field polynomial x^16 + x^12 + x^3 + x + 1 with generator alpha = 2.

#include <array>
#include <cstddef>
#include <cstdint>
#include <stdexcept>

namespace oac::gf16 {

constexpr unsigned order = 65535;
constexpr unsigned polynomial = 0x1100b;

class Field {
public:
    Field() {
        unsigned value = 1;
        for (unsigned index = 0; index < order; ++index) {
            exponents_[index] = exponents_[index + order] = static_cast<std::uint16_t>(value);
            logarithms_[value] = static_cast<std::uint16_t>(index);
            value <<= 1;
            if ((value & 0x10000) != 0) {
                value ^= polynomial;
            }
        }
    }

    std::uint16_t multiply(std::uint16_t left, std::uint16_t right) const {
        if (left == 0 || right == 0) {
            return 0;
        }
        return exponents_[unsigned(logarithms_[left]) + logarithms_[right]];
    }

    std::uint16_t divide(std::uint16_t left, std::uint16_t right) const {
        if (right == 0) {
            throw std::invalid_argument("Zero divisor in recovery equations");
        }
        if (left == 0) {
            return 0;
        }
        return exponents_[(unsigned(logarithms_[left]) + order - logarithms_[right]) % order];
    }

    // alpha^exponent; exponents are taken modulo the multiplicative order.
    std::uint16_t power(std::uint64_t exponent) const { return exponents_[exponent % order]; }

    // The exponent e with alpha^e == value. Zero has no logarithm.
    unsigned logarithm(std::uint16_t value) const {
        if (value == 0) {
            throw std::invalid_argument("Zero has no field logarithm");
        }
        return logarithms_[value];
    }

private:
    std::array<std::uint16_t, std::size_t{order} * 2> exponents_{};
    std::array<std::uint16_t, order + 1> logarithms_{};
};

inline const Field& field() {
    static const Field result;
    return result;
}

}  // namespace oac::gf16
