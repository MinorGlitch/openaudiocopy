#include "libburn.hpp"
#include "linux_device.hpp"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <libburn/libburn.h>
#include <memory>
#include <set>
#include <thread>
#include <vector>

namespace oac::libburn {
using namespace burn;
namespace {
void require(int result, const char* operation) {
    if (result <= 0) {
        throw std::runtime_error(std::string("libburn: ") + operation);
    }
}

struct Message {
    std::string severity, text;
    int code;
    bool problem() const {
        return severity == "SORRY" || severity == "MISHAP" || severity == "FAILURE" ||
               severity == "FATAL" || severity == "ABORT";
    }
    // 0x0002010f is libburn's report of a command the drive answered with sense.
    bool refused_command() const {
        return code == 0x0002010f && text.rfind("SCSI error condition", 0) == 0;
    }
};

// Forwards libburn's queued messages as diagnostic events for the saved report.
// Without them a failed write or erase cannot say what the drive refused.
class Journal {
    std::vector<std::string> problems_;

public:
    std::vector<Message> forward() {
        std::vector<Message> messages;
        std::vector<char> text(BURN_MSGS_MESSAGE_LEN);
        char severity[80];
        int code = 0, os_error = 0;

        // Bounded per call, so a flood cannot stall the loop that polls the drive.
        while (messages.size() < 256 && burn_msgs_obtain(const_cast<char*>("ALL"), &code,
                                            text.data(), &os_error, severity) > 0) {
            Message message{severity, text.data(), code};
            char number[16];
            std::snprintf(number, sizeof(number), "0x%08x", static_cast<unsigned>(code));
            emit({{"event", "diagnostic"}, {"severity", message.severity}, {"code", number},
                {"message", message.text}});

            if (message.problem()) {
                if (problems_.size() == 6) {
                    problems_.erase(problems_.begin());
                }
                problems_.push_back(message.severity + ": " + message.text);
            }
            messages.push_back(std::move(message));
        }
        return messages;
    }

    // The most recent problems libburn reported, for the error shown to the user.
    std::string reasons() const {
        if (problems_.empty()) {
            return "libburn reported no reason";
        }
        std::string joined;
        for (const auto& problem : problems_) {
            joined += (joined.empty() ? "" : "; ") + problem;
        }
        return joined;
    }

    // An exception may be unwinding: the messages explaining it must still leave.
    ~Journal() {
        best_effort([this] { forward(); });
    }
};

struct Drive {
    burn_drive_info* info = nullptr;
    explicit Drive(const std::string& path) {
        require(burn_drive_scan_and_grab(&info, const_cast<char*>(path.c_str()), 0),
            "Cannot acquire recorder exclusively");
    }
    ~Drive() {
        if (info) {
            burn_drive_release(info[0].drive, 0);
            burn_drive_info_free(info);
        }
    }
    Drive(const Drive&) = delete;
    burn_drive* get() const { return info[0].drive; }
};

using Disc = std::unique_ptr<burn_disc, decltype(&burn_disc_free)>;
using Session = std::unique_ptr<burn_session, decltype(&burn_session_free)>;
using NativeTrack = std::unique_ptr<burn_track, decltype(&burn_track_free)>;
using Source = std::unique_ptr<burn_source, decltype(&burn_source_free)>;
using Options = std::unique_ptr<burn_write_opts, decltype(&burn_write_opts_free)>;

Json describe(const burn_drive_info& drive) {
    char path[BURN_DRIVE_ADR_LEN];
    require(burn_drive_d_get_adr(drive.drive, path), "Cannot identify recorder");
    return {{"identifier", linux_device::identity(path)},
        {"name", std::string(drive.vendor) + " " + drive.product}};
}

void require_generation(const std::string& path, const std::string& generation) {
    if (linux_device::generation(path) != generation) {
        throw std::runtime_error("The disc was removed or replaced; inspect it again");
    }
}

// Feature 002Eh (CD Mastering), byte 4, as libburn reads it. The feature is
// listed whether or not it is current for the inserted disc.
int mastering_flags(Drive& drive) {
    unsigned char flags = 0, length = 0;
    unsigned char* data = nullptr;
    int result = -1;
    if (burn_drive_get_feature(drive.get(), 0x2e, &flags, &length, &data, nullptr) > 0 && data &&
        length >= 1) {
        result = data[0];
    }
    std::free(data);
    return result;
}

// Report what the drive says; null where it gives no answer. A constant here
// would present our expectation as a detected feature. libburn's own
// sao_block_types is such a constant: it is attributed to every burner unprobed.
Json capabilities(Drive& drive, int flags) {
    // Bit 5 is session-at-once; bit 0 is recording of R-W subchannel data
    // supplied with it, which is how CD-Text reaches the lead-in. A clear R-W
    // bit has not been shown to rule CD-Text out, so only a set bit is reported.
    Json session_at_once = nullptr, cd_text = nullptr;
    if (flags >= 0) {
        session_at_once = (flags & 0x20) != 0;
        if (flags & 1) {
            cd_text = true;
        }
    }
    // The cue sheet of a session-at-once write carries every index and pregap,
    // so both follow that mode. MMC has no capability bit for writing MCN or
    // ISRC through the cue sheet.
    bool simulation = drive.info[0].write_simulate != 0;
    return {{"cd_text", cd_text}, {"codes", nullptr}, {"indices", session_at_once},
        {"recorded_pregaps", session_at_once}, {"negative_prefix", false},
        {"simulation", simulation}, {"capacity_test", simulation},
        // libburn 1.5.6 and later write past the announced size in
        // session-at-once mode when forced, as EAC's overburn does.
        {"overburn", session_at_once},
        // libburn pads a track under four seconds with silence to reach them.
        {"short_tracks", false},
        // A session-at-once write can keep the disc open and start its track
        // numbers elsewhere, but libburn writes sessions at once only on a
        // blank disc.
        {"leave_open", session_at_once}, {"first_track_number", session_at_once},
        {"append_session", false}};
}

// Silence for the simulated write of Test CD-R Capacity, or the session's
// prepared audio.
struct Stream {
    std::unique_ptr<PcmFile> file;
    std::int64_t position, remaining, length;
};
int read_stream(burn_source* source, unsigned char* buffer, int bytes) {
    auto& stream = *static_cast<Stream*>(source->data);
    try {
        if (bytes < 0) {
            return -1;
        }
        auto count = static_cast<int>(std::min<std::int64_t>(bytes, stream.remaining));
        if (stream.file) {
            stream.file->read(
                stream.position, reinterpret_cast<char*>(buffer), static_cast<std::size_t>(count));
        } else {
            std::memset(buffer, 0, static_cast<std::size_t>(count));
        }
        stream.remaining -= count;
        stream.position += count;
        return count;
    } catch (...) {
        return -1;
    }
}
burn_source* stream_source(std::unique_ptr<Stream> stream) {
    auto* result = static_cast<burn_source*>(std::calloc(1, sizeof(burn_source)));
    if (!result) {
        throw std::bad_alloc();
    }
    result->refcount = 1;
    result->data = stream.release();
    result->read = read_stream;
    result->get_size = [](burn_source* s) -> off_t {
        return static_cast<Stream*>(s->data)->length;
    };
    result->set_size = [](burn_source* s, off_t n) {
        return n == static_cast<Stream*>(s->data)->length ? 1 : 0;
    };
    result->free_data = [](burn_source* s) {
        delete static_cast<Stream*>(s->data);
    };
    return result;
}
burn_source* silence(std::int64_t sectors) {
    auto bytes = sectors * sector_bytes;
    return stream_source(std::make_unique<Stream>(Stream{nullptr, 0, bytes, bytes}));
}
burn_source* audio(const Plan& plan, std::int64_t start, std::int64_t end) {
    auto bytes = (end - start) * sector_bytes;
    auto position = (start - plan.session.program) * sector_bytes;
    return stream_source(
        std::make_unique<Stream>(Stream{std::make_unique<PcmFile>(plan), position, bytes, bytes}));
}

void text_value(burn_session* session, burn_track* track, int type, const std::string& value) {
    auto bytes = latin1(value);
    auto* payload = reinterpret_cast<unsigned char*>(bytes.data());
    // CD-Text values are a few hundred bytes; libburn takes the length with its terminator.
    const auto length = static_cast<int>(bytes.size() + 1);
    int ok = track ? burn_track_set_cdtext(track, 0, type, nullptr, payload, length, 0)
                   : burn_session_set_cdtext(session, 0, type, nullptr, payload, length, 0);
    require(ok, "Cannot preserve CD-Text");
}

Disc layout(const Plan& plan) {
    if (!plan.session.first()) {
        throw std::runtime_error("libburn writes only a first session at once");
    }
    Disc disc(burn_disc_create(), burn_disc_free);
    Session session(burn_session_create(), burn_session_free);
    if (!disc || !session) {
        throw std::bad_alloc();
    }
    require(burn_disc_add_session(disc.get(), session.get(), BURN_POS_END), "Cannot add session");
    require(burn_session_set_start_tno(session.get(), plan.session.first_track, 0),
        "Cannot set the first track number");

    // libburn writes packs for every type that has a payload, even an empty
    // one; name only the types this disc has text for, as the raw image does.
    const auto types = text_types(plan);
    for (int type : types) {
        text_value(session.get(), nullptr, type, album_text(plan, type));
    }
    for (const auto& item : plan.tracks) {
        NativeTrack track(burn_track_create(), burn_track_free);
        if (!track) {
            throw std::bad_alloc();
        }
        int flags =
            BURN_AUDIO | (item.copy ? BURN_COPY : 0) | (item.emphasis ? BURN_PREEMPHASIS : 0);
        burn_track_define_data(track.get(), 0, 0, 0, flags);
        // libburn supplies the mandatory silent -150..-1 prefix itself.
        auto start = std::max<std::int64_t>(item.start, 0);
        Source input(audio(plan, start, item.end), burn_source_free);
        if (burn_track_set_source(track.get(), input.get()) != BURN_SOURCE_OK) {
            throw std::runtime_error("Cannot attach prepared track audio");
        }
        require(burn_track_set_index(track.get(), start < item.index_one ? 0 : 1, 0, 0),
            "Cannot set first index");
        if (start < item.index_one) {
            require(burn_track_set_index(
                        track.get(), 1, static_cast<unsigned>(item.index_one - start), 0),
                "Cannot set recorded pregap");
        }
        int index = 2;
        for (auto address : item.indices) {
            require(burn_track_set_index(
                        track.get(), index++, static_cast<unsigned>(address - start), 0),
                "Cannot set track index");
        }
        if (!item.isrc.empty()) {
            auto isrc = item.isrc;
            require(burn_track_set_isrc_string(track.get(), isrc.data(), 0), "Cannot set ISRC");
        }
        for (int type : types) {
            text_value(session.get(), track.get(), type, track_text(item, type));
        }
        require(
            burn_session_add_track(session.get(), track.get(), BURN_POS_END), "Cannot add track");
    }
    if (plan.has_text()) {
        unsigned char* packs = nullptr;
        int count = 0;
        int result = burn_cdtext_from_session(session.get(), &packs, &count, 0);
        std::free(packs);
        require(result, "CD-Text exceeds the disc format limits");
    }
    return disc;
}

void wait_write(Drive& drive, Journal& journal, const Plan& plan) {
    const int last_track = static_cast<int>(plan.tracks.size()) - 1;
    bool abort_sent = false, last_track_started = false, late_cancel_reported = false;

    // Consecutive polls in which libburn had accepted the last track's final
    // sector. The progress fields are read without a lock, so one sample alone
    // is not trusted.
    int accepted_polls = 0;

    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        journal.forward();
        if (phase == BURN_DRIVE_IDLE) {
            break;
        }

        if (state.track == last_track && state.sectors > 0) {
            last_track_started = true;
        }
        if (last_track_started && state.sector >= state.sectors) {
            ++accepted_polls;
        } else {
            accepted_polls = 0;
        }

        // Once all audio is with libburn, only the drive's own closing work
        // remains. Aborting then would discard a disc that is being completed,
        // and libburn would call the finished write a failure.
        bool closing = accepted_polls >= 2;
        if (cancelled.load() && !abort_sent) {
            if (!closing) {
                burn_drive_cancel(drive.get());
                abort_sent = true;
            } else if (!late_cancel_reported) {
                emit({{"event", "warning"},
                    {"message", "Cancellation arrived after all audio had been written; the "
                                "recorder is finishing the disc."}});
                late_cancel_reported = true;
            }
        }

        bool writing = phase == BURN_DRIVE_WRITING || phase == BURN_DRIVE_WRITING_LEADIN ||
                       phase == BURN_DRIVE_WRITING_PREGAP;
        bool finishing = closing || phase == BURN_DRIVE_CLOSING_TRACK ||
                         phase == BURN_DRIVE_CLOSING_SESSION || phase == BURN_DRIVE_WRITING_LEADOUT;
        const char* stage = abort_sent  ? "Cancelling"
                            : finishing ? "Finishing disc"
                            : writing   ? "Writing"
                                        : "Checking recorder";

        // libburn counts sectors within the current track, from that track's
        // first address. Report the position on the whole disc.
        std::int64_t done = 0;
        if (finishing) {
            done = plan.lead_out;
        } else if (phase == BURN_DRIVE_WRITING && state.sectors > 0) {
            done = std::clamp<std::int64_t>(
                static_cast<std::int64_t>(state.start_sector) + state.sector, 0, plan.lead_out);
        }
        // The drive's buffer, as libburn last read it.
        int buffer = -1;
        if (writing && state.buffer_capacity > 0 &&
            state.buffer_available <= state.buffer_capacity) {
            buffer = static_cast<int>(
                100ULL * (state.buffer_capacity - state.buffer_available) / state.buffer_capacity);
        }
        progress(stage, done, plan.lead_out, plan.session.first_track + std::max(0, state.track),
            buffer);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }

    journal.forward();
    if (!burn_drive_wrote_well(drive.get())) {
        if (abort_sent) {
            throw Cancelled();
        }
        throw std::runtime_error("The recorder did not complete writing: " + journal.reasons());
    }
}

void wait_erase(Drive& drive, Journal& journal) {
    bool cancel_reported = false;
    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        journal.forward();
        if (phase == BURN_DRIVE_IDLE) {
            break;
        }

        // A blank command cannot be interrupted, and libburn does not try.
        // Marking it cancelled would only mislabel an erase that completes.
        if (cancelled.load() && !cancel_reported) {
            emit({{"event", "warning"},
                {"message", "Erasing cannot be interrupted; the recorder is completing it."}});
            cancel_reported = true;
        }
        progress("Erasing", std::max(0, state.sector), std::max(0, state.sectors));
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }

    journal.forward();
    if (!burn_drive_wrote_well(drive.get())) {
        throw std::runtime_error("The recorder did not complete erasing: " + journal.reasons());
    }
}

void set_speed(Drive& drive, Journal& journal, std::int64_t kbps) {
    // Plain SET CD SPEED, as cdrskin sends it. Reading stays at the drive's
    // maximum so the read-back that follows is not left at 1x; a write rate of
    // zero selects the maximum. A drive that refuses the command chooses its
    // own speed: that is reported, and is no reason to abandon the burn.
    journal.forward();
    burn_drive_set_speed(drive.get(), 0, static_cast<int>(kbps));
    for (const auto& message : journal.forward()) {
        if (message.refused_command()) {
            emit({{"event", "warning"},
                {"message",
                    "The recorder did not accept the writing speed and will choose its own. " +
                        message.text}});
        }
    }
}
}  // namespace

Library::Library() {
    require(burn_initialize(), "Cannot initialize");
    // Queue every message and print none. libburn records each refused SCSI
    // command and its sense data at DEBUG severity.
    burn_msgs_set_severities(
        const_cast<char*>("ALL"), const_cast<char*>("NEVER"), const_cast<char*>("OAC"));
}

Library::~Library() {
    burn_finish();
}

Json discover() {
    burn_drive_info* info = nullptr;
    unsigned count = 0;
    int status;
    do {
        status = burn_drive_scan(&info, &count);
        if (!status) {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }
    } while (!status);
    require(status, "Recorder discovery failed");
    std::unique_ptr<burn_drive_info, decltype(&burn_drive_info_free)> owner(
        info, burn_drive_info_free);
    Json result = Json::array();
    for (unsigned i = 0; i < count; ++i) {
        if (info[i].write_cdr || info[i].write_cdrw) {
            result.push_back(describe(info[i]));
        }
    }
    return result;
}

Json inspect(const std::string& path) {
    Drive drive(path);
    int profile = 0, start = 0, end = 0;
    char name[80];
    require(burn_disc_get_profile(drive.get(), &profile, name), "Cannot identify disc type");
    std::string kind = profile == 8    ? "CD-ROM"
                       : profile == 9  ? "CD-R"
                       : profile == 10 ? "CD-RW"
                                       : "Other";
    if (kind == "CD-R" || kind == "CD-RW") {
        require(burn_disc_read_atip(drive.get()), "Cannot read disc capacity");
        require(burn_drive_get_start_end_lba(drive.get(), &start, &end, 0),
            "Cannot read disc capacity");
    }
    burn_speed_descriptor* list = nullptr;
    burn_drive_get_speedlist(drive.get(), &list);
    std::set<int> speeds;
    for (auto* item = list; item; item = item->next) {
        if (item->write_speed > 0 && item->source != 3) {
            speeds.insert(item->write_speed);
        }
    }
    burn_drive_free_speedlist(&list);
    auto flags = mastering_flags(drive);
    // Recorded sectors, for EAC's "Used space".
    Json used = nullptr;
    if (auto* disc = burn_drive_get_disc(drive.get())) {
        used = std::max(0, burn_disc_get_sectors(disc));
        burn_disc_free(disc);
    }
    return {{"recorder", describe(drive.info[0])}, {"generation", linux_device::generation(path)},
        {"kind", kind}, {"blank", burn_disc_get_status(drive.get()) == BURN_DISC_BLANK},
        {"erasable", burn_disc_erasable(drive.get()) != 0}, {"capacity", std::max(end, 0)},
        {"speeds", speeds}, {"capabilities", capabilities(drive, flags)}, {"mastering", flags},
        {"used", used}};
}

void validate(const Plan& plan) {
    if (plan.session.first()) {
        layout(plan);
    }
}

Json text_packs(const Plan& plan) {
    auto disc = layout(plan);
    int sessions = 0;
    auto** session = burn_disc_get_sessions(disc.get(), &sessions);
    if (!session || sessions != 1) {
        throw std::runtime_error("Cannot read the authored session");
    }

    unsigned char* packs = nullptr;
    int count = 0;
    require(burn_cdtext_from_session(session[0], &packs, &count, 0), "Cannot render CD-Text");
    std::unique_ptr<unsigned char, decltype(&std::free)> owner(packs, std::free);

    Json result = Json::array();
    constexpr char hex[] = "0123456789abcdef";
    for (int pack = 0; pack < count; ++pack) {
        std::string bytes;
        for (int i = 0; i < 18; ++i) {
            auto value = packs[pack * 18 + i];
            bytes += hex[value >> 4];
            bytes += hex[value & 15];
        }
        result.push_back(bytes);
    }
    return result;
}

void write(
    const std::string& path, const std::string& generation, const Json& request, const Plan& plan) {
    Journal journal;
    auto disc = layout(plan);
    Drive drive(path);
    require_generation(path, generation);
    if (burn_disc_get_status(drive.get()) != BURN_DISC_BLANK) {
        throw std::runtime_error("The disc is no longer blank; inspect it again");
    }

    Options options(burn_write_opts_new(drive.get()), burn_write_opts_free);
    if (!options) {
        throw std::bad_alloc();
    }
    require(burn_write_opts_set_write_type(options.get(), BURN_WRITE_SAO, BURN_BLOCK_SAO),
        "Session-at-once writing is unavailable");
    require(burn_write_opts_set_simulate(options.get(), request.at("simulate").get<bool>()),
        "Test writing is unavailable");
    burn_write_opts_set_multi(options.get(), request.at("leave_open").get<bool>() ? 1 : 0);
    burn_write_opts_set_force(options.get(), request.at("overburn").get<bool>() ? 1 : 0);
    burn_write_opts_set_underrun_proof(options.get(), 1);
    if (!plan.catalog.empty()) {
        auto catalog = plan.catalog;
        burn_write_opts_set_mediacatalog(
            options.get(), reinterpret_cast<unsigned char*>(catalog.data()));
        burn_write_opts_set_has_mediacatalog(options.get(), 1);
    }
    set_speed(drive, journal, integer(request, "speed_kbps", 0, 1000000));
    char reasons[BURN_REASONS_LEN]{};
    if (burn_precheck_write(options.get(), disc.get(), reasons, 0) <= 0) {
        throw std::runtime_error(std::string("Recorder cannot write this layout: ") + reasons);
    }
    check_cancel();
    burn_disc_write(options.get(), disc.get());
    wait_write(drive, journal, plan);
}

// EAC's Test CD-R Capacity: a simulated (laser off) session-at-once write of
// silence, allowed past the nominal capacity. Where the drive stops accepting
// it is the disc's real capacity. Nothing is recorded, so it can be cancelled.
Json capacity(const std::string& path, const std::string& generation, const Json& request) {
    Journal journal;
    Drive drive(path);
    require_generation(path, generation);
    if (burn_disc_get_status(drive.get()) != BURN_DISC_BLANK) {
        throw std::runtime_error("Insert a blank CD-R or CD-RW to test its capacity");
    }
    if (!drive.info[0].write_simulate) {
        throw std::runtime_error("This recorder cannot simulate writing");
    }
    auto sectors = integer(request, "sectors", shortest_track, last_address);

    Disc disc(burn_disc_create(), burn_disc_free);
    Session session(burn_session_create(), burn_session_free);
    NativeTrack track(burn_track_create(), burn_track_free);
    if (!disc || !session || !track) {
        throw std::bad_alloc();
    }
    require(burn_disc_add_session(disc.get(), session.get(), BURN_POS_END), "Cannot add session");
    burn_track_define_data(track.get(), 0, 0, 0, BURN_AUDIO);
    Source input(silence(sectors), burn_source_free);
    if (burn_track_set_source(track.get(), input.get()) != BURN_SOURCE_OK) {
        throw std::runtime_error("Cannot attach the test audio");
    }
    require(burn_session_add_track(session.get(), track.get(), BURN_POS_END), "Cannot add track");

    Options options(burn_write_opts_new(drive.get()), burn_write_opts_free);
    if (!options) {
        throw std::bad_alloc();
    }
    require(burn_write_opts_set_write_type(options.get(), BURN_WRITE_SAO, BURN_BLOCK_SAO),
        "Session-at-once writing is unavailable");
    // Only a simulation may run here: a real write past the capacity would
    // ruin the disc.
    require(burn_write_opts_set_simulate(options.get(), 1), "Test writing is unavailable");
    burn_write_opts_set_multi(options.get(), 0);
    burn_write_opts_set_underrun_proof(options.get(), 1);
    // libburn 1.5.6 and later let a forced write exceed the announced capacity.
    burn_write_opts_set_force(options.get(), 1);
    burn_drive_set_speed(
        drive.get(), 0, static_cast<int>(integer(request, "speed_kbps", 0, 1000000)));
    char reasons[BURN_REASONS_LEN]{};
    if (burn_precheck_write(options.get(), disc.get(), reasons, 0) <= 0) {
        throw std::runtime_error(std::string("Recorder cannot simulate this write: ") + reasons);
    }

    check_cancel();
    burn_disc_write(options.get(), disc.get());
    std::int64_t reached = 0;
    bool abort_sent = false;
    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        journal.forward();
        if (phase == BURN_DRIVE_IDLE) {
            break;
        }
        if (cancelled.load() && !abort_sent) {
            burn_drive_cancel(drive.get());
            abort_sent = true;
        }
        if (phase == BURN_DRIVE_WRITING && state.sectors > 0) {
            reached = std::max<std::int64_t>(reached,
                std::clamp<std::int64_t>(
                    static_cast<std::int64_t>(state.start_sector) + state.sector, 0, sectors));
        }
        progress(abort_sent ? "Cancelling" : "Testing capacity", reached, sectors);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    journal.forward();
    bool complete = burn_drive_wrote_well(drive.get()) != 0;
    if (abort_sent && !complete) {
        throw Cancelled();
    }
    return {{"reached", complete ? sectors : reached}, {"complete", complete}};
}

void erase(const std::string& path, bool quick) {
    Journal journal;
    Drive drive(path);
    check_cancel();
    // A fast blank erases the table of contents only, as EAC's Quick Erase.
    burn_disc_erase(drive.get(), quick ? 1 : 0);
    wait_erase(drive, journal);
}
}  // namespace oac::libburn
