// Decode word errors and known suspect positions from CTDB syndrome differences.
//
// A difference that the parity cannot explain is an ordinary outcome while
// searching read offsets, so failures are returned rather than thrown.

#include "kernels.hpp"

#include "field.hpp"

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace oac {
namespace {

using gf16::field;

// Polynomials hold coefficients from the constant term to the highest power.
using Polynomial = std::vector<std::uint16_t>;

void trim(Polynomial& values) {
    while (values.size() > 1 && values.back() == 0) {
        values.pop_back();
    }
}

bool is_zero(const Polynomial& values) {
    return values.size() == 1 && values[0] == 0;
}

Polynomial monic(const Polynomial& values) {
    Polynomial result(values.size());
    for (std::size_t index = 0; index < values.size(); ++index) {
        result[index] = field().divide(values[index], values.back());
    }
    return result;
}

// Divides `values` by `divisor` in place, leaving the remainder; returns the quotient.
Polynomial divide_out(Polynomial& values, const Polynomial& divisor) {
    Polynomial result(values.size() >= divisor.size() ? values.size() - divisor.size() + 1 : 1);
    while (values.size() >= divisor.size() && !is_zero(values)) {
        const auto offset = values.size() - divisor.size();
        const auto scale = field().divide(values.back(), divisor.back());
        result[offset] = scale;
        for (std::size_t index = 0; index < divisor.size(); ++index) {
            values[offset + index] ^= field().multiply(scale, divisor[index]);
        }
        trim(values);
    }
    trim(result);
    return result;
}

Polynomial remainder(Polynomial values, const Polynomial& divisor) {
    divide_out(values, divisor);
    return values;
}

Polynomial gcd(Polynomial left, Polynomial right) {
    while (!is_zero(right)) {
        auto next = remainder(left, right);
        left = std::move(right);
        right = std::move(next);
    }
    return monic(left);
}

// Factors with field traces instead of scanning every possible sample position.
// The trace pairing separates any two field elements in at most 16 basis steps.
const char* roots(const Polynomial& coefficients, std::vector<std::uint16_t>& result) {
    const auto polynomial = monic(coefficients);
    const auto degree = polynomial.size() - 1;
    std::vector<Polynomial> factors{polynomial};
    const auto linear = [](const Polynomial& factor) {
        return factor.size() == 2;
    };
    for (unsigned bit = 0; bit < 16 && !std::all_of(factors.begin(), factors.end(), linear);
        ++bit) {
        auto term = remainder({0, static_cast<std::uint16_t>(1u << bit)}, polynomial);
        Polynomial trace(degree, 0);
        for (unsigned step = 0; step < 16; ++step) {
            for (std::size_t index = 0; index < term.size(); ++index) {
                trace[index] ^= term[index];
            }
            Polynomial squared(2 * term.size() - 1, 0);
            for (std::size_t index = 0; index < term.size(); ++index) {
                squared[2 * index] = field().multiply(term[index], term[index]);
            }
            trim(squared);
            term = remainder(std::move(squared), polynomial);
        }
        trim(trace);

        std::vector<Polynomial> split;
        for (const auto& factor : factors) {
            if (linear(factor)) {
                split.push_back(factor);
                continue;
            }
            auto divisor = gcd(factor, trace);
            if (divisor.size() <= 1 || divisor.size() >= factor.size()) {
                split.push_back(factor);
                continue;
            }
            auto rest = factor;
            auto quotient = divide_out(rest, divisor);
            if (!is_zero(rest)) {
                return "Recovery locator did not factor exactly";
            }
            split.push_back(std::move(divisor));
            split.push_back(std::move(quotient));
        }
        factors = std::move(split);
    }

    if (factors.size() != degree || !std::all_of(factors.begin(), factors.end(), linear)) {
        return "Recovery locator has no distinct field roots";
    }
    result.clear();
    for (const auto& factor : factors) {
        result.push_back(field().divide(factor[0], factor[1]));
    }
    std::sort(result.begin(), result.end());
    if (result.front() == 0 || std::adjacent_find(result.begin(), result.end()) != result.end()) {
        return "Recovery locator has invalid roots";
    }
    return nullptr;
}

// Solves sum(magnitude_j * alpha^(exponent_j * i)) = syndrome_i for the magnitudes.
const char* magnitudes(const std::vector<unsigned>& exponents,
    std::span<const std::uint16_t> syndrome, std::vector<std::uint16_t>& result) {
    const auto size = exponents.size();
    std::vector<std::vector<std::uint16_t>> rows(size, std::vector<std::uint16_t>(size + 1));
    for (std::size_t index = 0; index < size; ++index) {
        for (std::size_t column = 0; column < size; ++column) {
            rows[index][column] = field().power(std::uint64_t{exponents[column]} * index);
        }
        rows[index][size] = syndrome[index];
    }
    for (std::size_t column = 0; column < size; ++column) {
        auto pivot = column;
        while (pivot < size && rows[pivot][column] == 0) {
            ++pivot;
        }
        if (pivot == size) {
            return "Singular recovery equations";
        }
        std::swap(rows[column], rows[pivot]);
        const auto scale = rows[column][column];
        for (auto& value : rows[column]) {
            value = field().divide(value, scale);
        }
        for (std::size_t index = 0; index < size; ++index) {
            if (index == column) {
                continue;
            }
            const auto factor = rows[index][column];
            for (std::size_t entry = 0; entry <= size; ++entry) {
                rows[index][entry] ^= field().multiply(factor, rows[column][entry]);
            }
        }
    }
    result.resize(size);
    for (std::size_t index = 0; index < size; ++index) {
        result[index] = rows[index][size];
    }
    return nullptr;
}

}  // namespace

Decoded try_decode(std::span<const std::uint16_t> syndrome, std::uint32_t blocks,
    bool search_offset, std::span<const std::uint32_t> erasures) {
    if (blocks < 1 || blocks > gf16::order) {
        throw std::invalid_argument("Invalid recovery block count");
    }
    std::vector<std::uint32_t> sorted_erasures(erasures.begin(), erasures.end());
    std::sort(sorted_erasures.begin(), sorted_erasures.end());
    if (erasures.size() > syndrome.size() ||
        std::adjacent_find(sorted_erasures.begin(), sorted_erasures.end()) !=
            sorted_erasures.end() ||
        (!sorted_erasures.empty() && sorted_erasures.back() >= blocks)) {
        throw std::invalid_argument("Invalid recovery erasure positions");
    }
    Decoded decoded;
    if (std::all_of(syndrome.begin(), syndrome.end(), [](auto value) { return value == 0; })) {
        return decoded;
    }

    std::vector<unsigned> exponents;
    exponents.reserve(syndrome.size());
    Polynomial reduced(syndrome.begin(), syndrome.end());
    for (const auto block : erasures) {
        const unsigned exponent = blocks - 1 - block;
        exponents.push_back(exponent);
        // S[j+1] + X*S[j] cancels the contribution at known location X. Each
        // erasure consumes one equation; unknown locations consume two.
        const auto factor = field().power(exponent);
        for (std::size_t index = 0; index + 1 < reduced.size(); ++index) {
            reduced[index] = static_cast<std::uint16_t>(
                reduced[index + 1] ^ field().multiply(factor, reduced[index]));
        }
        reduced.pop_back();
    }
    const auto known = exponents.size();
    const bool unexplained =
        std::any_of(reduced.begin(), reduced.end(), [](auto value) { return value != 0; });
    const auto polynomial = unexplained ? locator(reduced) : Polynomial{1};
    const auto degree = polynomial.size() - 1;
    const auto used = 2 * degree + known;
    // At unknown offsets, arbitrary differences commonly fit a full-capacity
    // recurrence. Require spare parity symbols, as the reference offset finder does.
    if (degree + known == 0 || used > syndrome.size() ||
        (search_offset && used >= syndrome.size())) {
        decoded.failure = "Damage exceeds the available parity data";
        return decoded;
    }

    if (degree != 0) {
        std::vector<std::uint16_t> found;
        decoded.failure = roots(polynomial, found);
        if (decoded.failure != nullptr) {
            return decoded;
        }
        for (const auto root : found) {
            exponents.push_back((gf16::order - field().logarithm(root)) % gf16::order);
        }
    }
    auto unique = exponents;
    std::sort(unique.begin(), unique.end());
    if (std::adjacent_find(unique.begin(), unique.end()) != unique.end()) {
        decoded.failure = "Recovery repeats an erasure location";
        return decoded;
    }
    if (unique.back() >= blocks) {
        decoded.failure = "Recovery points outside the checksum window";
        return decoded;
    }
    std::vector<std::uint16_t> values;
    decoded.failure = magnitudes(exponents, syndrome, values);
    if (decoded.failure != nullptr) {
        return decoded;
    }
    // A disputed location may already contain the correct value. Its zero
    // magnitude is legitimate; unknown-error roots must describe actual changes.
    if (std::any_of(values.begin() + static_cast<std::ptrdiff_t>(known), values.end(),
            [](auto value) { return value == 0; })) {
        decoded.failure = "Recovery contains an empty correction";
        return decoded;
    }
    for (std::size_t index = 0; index < syndrome.size(); ++index) {
        std::uint16_t actual = 0;
        for (std::size_t entry = 0; entry < exponents.size(); ++entry) {
            actual ^= field().multiply(
                values[entry], field().power(std::uint64_t{exponents[entry]} * index));
        }
        if (actual != syndrome[index]) {
            decoded.failure = "Recovery does not satisfy every syndrome";
            return decoded;
        }
    }

    for (std::size_t entry = 0; entry < exponents.size(); ++entry) {
        if (values[entry] != 0) {
            decoded.corrections.emplace_back(blocks - 1 - exponents[entry], values[entry]);
        }
    }
    std::sort(decoded.corrections.begin(), decoded.corrections.end());
    return decoded;
}

std::vector<std::pair<std::uint32_t, std::uint16_t>> decode(std::span<const std::uint16_t> syndrome,
    std::uint32_t blocks, bool search_offset, std::span<const std::uint32_t> erasures) {
    auto decoded = try_decode(syndrome, blocks, search_offset, erasures);
    if (decoded.failure != nullptr) {
        throw std::invalid_argument(decoded.failure);
    }
    return std::move(decoded.corrections);
}

}  // namespace oac
