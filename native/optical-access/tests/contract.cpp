#include "contract.hpp"

#include <array>
#include <iostream>
#include <stdexcept>
#include <string>

using namespace oac::optical;

namespace {
unsigned checks{};

void check(bool passed, const char* message) {
    ++checks;
    if (!passed) {
        throw std::runtime_error(message);
    }
}

template <class Function>
void rejects(Function function, const char* message) {
    bool rejected = false;
    try {
        function();
    } catch (const std::invalid_argument&) {
        rejected = true;
    }
    check(rejected, message);
}

void sense_checks() {
    std::array<std::uint8_t, 18> fixed{};
    fixed[0] = 0x70;
    fixed[2] = 6;
    fixed[12] = 0x29;
    check(changed_sense(fixed, 2), "Reset Unit Attention must invalidate the insertion");
    fixed[12] = 0x28;
    check(changed_sense(fixed, 2), "Media-change Unit Attention must invalidate the insertion");
    fixed[2] = 3;
    fixed[12] = 0x11;
    check(!changed_sense(fixed, 2), "A medium read error is not a media replacement");
    fixed[2] = 2;
    fixed[12] = 0x3a;
    check(changed_sense(fixed, 2), "No-medium response must invalidate the insertion");
    check(!changed_sense(fixed, 0), "Sense bytes on a GOOD task do not describe a failure");
    const std::array<std::uint8_t, 4> descriptor{0x72, 6, 0x29, 0};
    check(changed_sense(descriptor, 2), "Descriptor sense must preserve Unit Attention");
    check(
        !changed_sense(std::span(fixed).first(8), 2), "Truncated fixed sense must not be indexed");
}

void lock_checks() {
    std::vector<std::uint8_t> mode(56);
    mode[1] = 54;
    mode[8] = 0x2a;
    mode[9] = 46;
    mode[14] = 3;
    check(locked_mode(mode), "Reported supported and engaged removal lock must be recognized");
    mode[14] = 1;
    check(!locked_mode(mode), "A supported but disengaged lock is insufficient");
    mode[14] = 2;
    check(!locked_mode(mode), "An unsupported lock must not establish continuity");
    mode[14] = 3;
    check(!locked_mode(std::span(mode).first(55)), "A truncated mode page must be rejected");
    mode[9] = 47;
    check(!locked_mode(mode), "A page extending beyond the declared response must be rejected");
    mode[9] = 46;
    mode.insert(mode.begin() + 8, 8, 0);
    mode[1] = 62;
    mode[7] = 8;
    check(locked_mode(mode), "Block descriptors must not shift lock parsing incorrectly");
    mode[6] = 1;
    check(!locked_mode(mode), "Oversized block descriptors must be rejected");
}

void toc_checks() {
    std::vector<std::uint8_t> toc(4096);
    toc[1] = 13;
    toc[2] = 1;
    toc[3] = 1;
    check(toc_bytes(toc).size() == 15, "TOC comparison must exclude unused receive-buffer bytes");
    rejects([&] { toc_bytes(std::span(toc).first(14)); }, "Truncated TOC must be rejected");
    toc[1] = 12;
    rejects([&] { toc_bytes(toc); }, "Partial TOC descriptors must be rejected");
    rejects([&] { toc_bytes({}); }, "Missing TOC header must be rejected");
}

void command_checks() {
    std::array<std::uint8_t, 12> read_cd{0xbe};
    validate_command(read_cd, std::size_t{64} * 2352, 10000);
    check(true, "Bounded READ CD must be accepted");
    rejects([&] { validate_command(std::span(read_cd).first(5), 0, 1000); },
        "Invalid CDB size must be rejected");
    rejects(
        [&] { validate_command(read_cd, 16777217, 1000); }, "Oversized transfer must be rejected");
    rejects([&] { validate_command(read_cd, 0, 0); }, "Unbounded timeout must be rejected");
    rejects([&] { validate_command(read_cd, 0, 600001); }, "Excessive timeout must be rejected");
    read_cd[0] = 0x1e;
    rejects(
        [&] { validate_command(read_cd, 0, 1000); }, "Commands must not alter the continuity lock");
    read_cd[0] = 0x1b;
    rejects([&] { validate_command(read_cd, 0, 1000); }, "Commands must not eject owned media");
}
}  // namespace

int main() {
    try {
        sense_checks();
        lock_checks();
        toc_checks();
        command_checks();
        std::cout << checks << " offline optical contract checks passed\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
