#include "raw_writer.hpp"
#include "raw_image.hpp"
#include <algorithm>

namespace oac {
namespace {
using namespace std::chrono_literals;
using mmc::DiscInformation;

// Sectors per WRITE command: 26 raw sectors stay under 64 KiB.
constexpr int sectors_per_write = 26;
// How long the drive may take to finish the session after the last data.
constexpr auto closing_limit = std::chrono::seconds(15min);

// The session's lead-in, as the disc and its ATIP describe it.
LeadIn session_lead_in(mmc::Drive& drive, const Plan& plan, bool leave_open) {
    auto disc = drive.disc_information();
    if (plan.session.first()) {
        if (disc.status != DiscInformation::Status::empty) {
            throw std::runtime_error("The disc is no longer blank; inspect it again");
        }
    } else if (disc.status != DiscInformation::Status::open ||
               disc.sessions + 1 != plan.session.number ||
               disc.next_lead_in != plan.session.lead_in()) {
        throw std::runtime_error(
            "The disc's next session is no longer where it was; inspect it again");
    }

    LeadIn lead_in{disc.next_lead_in, leave_open, disc.last_lead_out};
    if (plan.session.first()) {
        // The first lead-in's C0 pointer repeats the ATIP's recording facts.
        if (auto atip = drive.atip()) {
            lead_in.start = atip->lead_in;
            lead_in.disc_lead_in = atip->lead_in;
            lead_in.last_lead_out = atip->last_lead_out;
            lead_in.writing_power = atip->writing_power;
        }
    }
    return lead_in;
}

void select_speed(mmc::Drive& drive, std::int64_t kbps) {
    // A drive that refuses the speed chooses its own: that is reported, and is
    // no reason to abandon the burn.
    try {
        drive.set_write_speed(kbps);
    } catch (const mmc::CommandError& error) {
        emit({{"event", "warning"},
            {"message",
                std::string(
                    "The recorder did not accept the writing speed and will choose its own. ") +
                    error.what()}});
    }
}

int track_at(const Plan& plan, std::int64_t sector) {
    for (const auto& track : plan.tracks) {
        if (sector < track.end) {
            return track.number;
        }
    }
    return plan.last_track();
}

// Writes the image from its lead-in to the end of its lead-out. Cancelling
// stops before the lead-out; once the audio is written, the session is
// finished so the disc stays readable.
void write_image(mmc::Drive& drive, RawImage& image, const Plan& plan) {
    std::vector<char> buffer(static_cast<std::size_t>(sectors_per_write) * RawImage::block_bytes);
    const auto total = plan.lead_out - plan.session.program;
    bool late_cancel_reported = false;
    for (auto sector = image.first_sector(); sector < image.end_sector();) {
        bool finishing = sector >= plan.lead_out;
        if (cancelled.load()) {
            if (!finishing) {
                throw Cancelled();
            }
            if (!late_cancel_reported) {
                emit({{"event", "warning"},
                    {"message", "Cancellation arrived after all audio had been written; the "
                                "recorder is finishing the disc."}});
                late_cancel_reported = true;
            }
        }
        auto count = static_cast<int>(
            std::min<std::int64_t>(sectors_per_write, image.end_sector() - sector));
        image.read_sectors(sector, count, buffer.data());
        drive.write(sector, count, buffer.data(), RawImage::block_bytes);
        sector += count;

        auto done = std::clamp<std::int64_t>(sector - plan.session.program, 0, total);
        progress(finishing ? "Finishing disc" : "Writing", done, total, track_at(plan, sector));
    }
}

// Holds the tray closed for the write, and opens it to the user afterwards.
struct TrayLock {
    mmc::Drive& drive;
    explicit TrayLock(mmc::Drive& value) : drive(value) { drive.prevent_removal(true); }
    ~TrayLock() {
        best_effort([this] { drive.prevent_removal(false); });
    }
    TrayLock(const TrayLock&) = delete;
};

// Lets the drive finish with the data it has before it is released.
void settle(mmc::Drive& drive) {
    drive.synchronize_cache();
    drive.wait_until_ready(closing_limit);
}

// One first-session track of silence, as long as the capacity test asks for.
Plan silent_plan(std::int64_t sectors) {
    Plan plan;
    plan.silence = true;
    plan.lead_out = sectors;
    plan.tracks.push_back({.number = 1,
        .start = -session_pregap,
        .index_one = 0,
        .end = sectors,
        .indices = {},
        .title = {},
        .performer = {},
        .composer = {},
        .isrc = {},
        .emphasis = false,
        .copy = false});
    return plan;
}
}  // namespace

RawWrite raw_write_request(const Json& request) {
    RawWrite result;
    result.simulate = request.at("simulate").get<bool>();
    result.leave_open = request.at("leave_open").get<bool>();
    result.speed_kbps = integer(request, "speed_kbps", 0, 1000000);
    return result;
}

void write_raw(mmc::Transport& transport, const Plan& plan, const RawWrite& request) {
    mmc::Drive drive(transport);
    progress("Checking recorder");
    drive.test_unit_ready();
    if (request.simulate && !drive.mastering().test_write) {
        throw std::runtime_error("This recorder cannot test-write in raw mode");
    }
    TrayLock tray(drive);
    RawImage image(plan, session_lead_in(drive, plan, request.leave_open));

    auto parameters =
        mmc::raw_write_parameters(drive.mode_sense(0x05), request.simulate, request.leave_open);
    drive.mode_select(parameters);
    select_speed(drive, request.speed_kbps);
    check_cancel();

    try {
        write_image(drive, image, plan);
    } catch (...) {
        // Whatever was written stays: let the drive settle before releasing it.
        best_effort([&] { settle(drive); });
        throw;
    }
    progress("Finishing disc", plan.lead_out - plan.session.program,
        plan.lead_out - plan.session.program, plan.last_track());
    settle(drive);
}

Json test_capacity_raw(mmc::Transport& transport, const Json& request) {
    auto sectors = integer(request, "sectors", shortest_track, last_address);
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    mmc::Drive drive(transport);
    progress("Checking recorder");
    drive.test_unit_ready();
    auto mastering = drive.mastering();
    if (!mastering.raw || !mastering.test_write) {
        throw std::runtime_error("This recorder cannot test-write in raw mode");
    }

    auto plan = silent_plan(sectors);
    TrayLock tray(drive);
    RawImage image(plan, session_lead_in(drive, plan, false));
    // Only a test write may run here: a real write past the capacity would
    // ruin the disc.
    drive.mode_select(mmc::raw_write_parameters(drive.mode_sense(0x05), true, false));
    select_speed(drive, speed);
    check_cancel();

    // The first write the drive refuses marks the disc's real end.
    std::int64_t reached = 0;
    bool complete = true;
    std::vector<char> buffer(static_cast<std::size_t>(sectors_per_write) * RawImage::block_bytes);
    try {
        for (auto sector = image.first_sector(); sector < image.end_sector();) {
            check_cancel();
            auto count = static_cast<int>(
                std::min<std::int64_t>(sectors_per_write, image.end_sector() - sector));
            image.read_sectors(sector, count, buffer.data());
            try {
                drive.write(sector, count, buffer.data(), RawImage::block_bytes);
            } catch (const mmc::CommandError&) {
                complete = false;
                break;
            }
            sector += count;
            reached = std::clamp<std::int64_t>(sector, 0, sectors);
            progress("Testing capacity", reached, sectors);
        }
    } catch (...) {
        best_effort([&] { settle(drive); });
        throw;
    }

    // A drive that took every block may still refuse the end of the session.
    try {
        settle(drive);
    } catch (const mmc::CommandError&) {
        complete = false;
    }
    return {{"reached", reached}, {"complete", complete}};
}

Json with_raw(Json capabilities, const mmc::Mastering& mastering) {
    const auto raw = raw_capabilities(mastering);
    for (const auto& [name, value] : raw.items()) {
        if (value == true) {
            capabilities[name] = true;
        }
    }
    return capabilities;
}

Json with_raw_capacity(Json capabilities, const mmc::Mastering& mastering) {
    capabilities["overburn"] = mastering.raw;
    capabilities["capacity_test"] = mastering.raw && mastering.test_write;
    return capabilities;
}

bool raw_required(const Plan& plan, bool numbers) {
    return !plan.session.first() || plan.has_short_tracks() || !prefix_is_silent(plan) ||
           (plan.session.first_track != 1 && !numbers);
}

Json raw_capabilities(const mmc::Mastering& mastering) {
    bool raw = mastering.raw;
    return {{"cd_text", raw}, {"codes", raw}, {"indices", raw}, {"recorded_pregaps", raw},
        {"negative_prefix", raw}, {"simulation", raw && mastering.test_write},
        {"short_tracks", raw}, {"leave_open", raw}, {"first_track_number", raw},
        {"append_session", raw && mastering.raw_multisession}};
}
}  // namespace oac
