#pragma once
// MMC commands and replies for writing audio CDs, independent of how a
// platform delivers a command to the drive.
#include "writer.hpp"
#include <chrono>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace oac::mmc {
using Bytes = std::vector<std::uint8_t>;

// A CD address in binary minutes, seconds and frames, as READ DISC
// INFORMATION and the ATIP report it. Lead-in times (90 minutes or more) are
// before sector zero.
std::int64_t sector(int minute, int second, int frame);
std::string msf_text(std::int64_t sector);

struct DiscInformation {
    enum class Status { empty, open, finished, other };
    Status status = Status::other;
    bool erasable = false;
    // Complete sessions, the number the next track gets, where the next
    // session's lead-in starts (the disc's first lead-in on a blank disc),
    // and the latest start of the outermost lead-out.
    int sessions = 0;
    int next_track = 1;
    // The last session was started and never finished, as after an
    // interrupted write.
    bool session_incomplete = false;
    std::int64_t next_lead_in = 0;
    std::int64_t last_lead_out = 0;
    int disc_type = -1;
};
DiscInformation parse_disc_information(const std::uint8_t* bytes, std::size_t received);
// EAC's Display CD-R Information, and an open disc's session facts.
Json disc_details(const DiscInformation& information);

struct Atip {
    std::int64_t lead_in = 0;
    std::int64_t last_lead_out = 0;
    // The first special-information byte, which holds the indicative writing
    // power; the C0 lead-in pointer repeats it.
    int writing_power = 0;
};
std::optional<Atip> parse_atip(const std::uint8_t* bytes, std::size_t received);

// Feature 002Eh (CD Mastering), byte 4 of its descriptor.
struct Mastering {
    bool session_at_once = false, raw = false, raw_multisession = false,
        test_write = false, subcode = false;
};
Mastering parse_mastering(std::uint8_t flags);

// Sense data and the drive's refusal of a command.
struct Sense {
    std::uint8_t key = 0, code = 0, qualifier = 0;
    std::string text() const;
    // "Not ready: long write in progress" or "operation in progress": the
    // drive is still busy with earlier data and the command may be repeated.
    bool busy() const { return key == 2 && code == 4 && (qualifier == 7 || qualifier == 8); }
};
Sense parse_sense(const std::uint8_t* bytes, std::size_t received);

struct CommandError : std::runtime_error {
    Sense sense;
    CommandError(const std::string& operation, const Sense& value)
        : std::runtime_error(operation + ": " + value.text()), sense(value) {}
};

enum class Direction { none, in, out };

// Delivers one command. Returns normally when the drive accepted it and
// throws CommandError with its sense when it refused it; any other failure
// to deliver it throws std::runtime_error.
class Transport {
public:
    virtual ~Transport() = default;
    virtual void execute(const Bytes& cdb, Direction direction, std::uint8_t* data,
                         std::size_t size, std::chrono::milliseconds timeout,
                         const char* operation) = 0;
};

// The commands the raw writer sends, over any transport.
class Drive {
    Transport& transport_;
public:
    explicit Drive(Transport& transport) : transport_(transport) {}
    void test_unit_ready();
    DiscInformation disc_information();
    std::optional<Atip> atip();
    Mastering mastering();
    Bytes mode_sense(int page);
    void mode_select(const Bytes& parameters);
    void set_write_speed(std::int64_t kbps);
    // Writes whole sectors of `block_bytes` each; repeats while the drive is
    // busy with earlier data.
    void write(std::int64_t sector, int count, const char* data, int block_bytes);
    void synchronize_cache();
    // Keeps the tray closed while a session is written.
    void prevent_removal(bool prevent);
    // Waits until the drive no longer reports a write in progress.
    void wait_until_ready(std::chrono::seconds limit);
};

// The Write Parameters mode page (05h) for a raw write: 2352 bytes of audio
// with 96 bytes of raw P-W subchannel per sector, written as given.
Bytes raw_write_parameters(const Bytes& current, bool test_write, bool leave_open);
} // namespace oac::mmc
