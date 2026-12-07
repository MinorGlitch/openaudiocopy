#pragma once
// OpenAudioCopy's own session writer: the whole session, lead-in and
// lead-out included, rendered here and written in the drive's raw mode. The
// drive adds nothing, so later sessions, leaving a disc open, any first track
// number and tracks under four seconds are all written exactly.
#include "mmc.hpp"

namespace oac {
struct RawWrite {
    bool simulate = false;
    bool leave_open = false;
    std::int64_t speed_kbps = 0;
};

RawWrite raw_write_request(const Json& request);

// Writes one session. The transport must own the drive exclusively.
void write_raw(mmc::Transport& transport, const Plan& plan, const RawWrite& request);

// EAC's Test CD-R Capacity: a test write (laser off) of a session of silence
// as long as the request's `sectors`, past the disc's nominal capacity. Where
// the drive refuses the next block is the disc's real end. Nothing is
// recorded. Returns how many sectors were accepted and whether all were. The
// transport must own the drive exclusively.
Json test_capacity_raw(mmc::Transport& transport, const Json& request);

// The capabilities a raw-capable drive reports, from its CD Mastering feature.
Json raw_capabilities(const mmc::Mastering& mastering);
// A platform writer's own capabilities, extended by what raw writing adds on a
// drive that has it.
Json with_raw(Json capabilities, const mmc::Mastering& mastering);
// For a platform whose own writer stops at the disc's nominal capacity: the
// raw writer writes past it, and its test write measures how far.
Json with_raw_capacity(Json capabilities, const mmc::Mastering& mastering);

// Whether a session needs the raw writer: what a session-at-once writer cannot
// write exactly. `numbers` says whether that writer can start the track
// numbers elsewhere.
bool raw_required(const Plan& plan, bool numbers);
}  // namespace oac
