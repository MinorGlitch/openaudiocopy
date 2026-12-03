#include "writer.hpp"
#include <libburn/libburn.h>
#include <linux/cdrom.h>
#include <linux/fs.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <algorithm>
#include <chrono>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <memory>
#include <set>
#include <thread>
#include <vector>

namespace oac {
using namespace burn;
namespace {
void require(int result, const char* operation) {
    if (result <= 0) throw std::runtime_error(std::string("libburn: ") + operation);
}
struct Library {
    Library() {
        require(burn_initialize(), "Cannot initialize");
        // Queue every message and print none. libburn records each refused SCSI
        // command and its sense data at DEBUG severity.
        burn_msgs_set_severities(const_cast<char*>("ALL"), const_cast<char*>("NEVER"), const_cast<char*>("OAC"));
    }
    ~Library() { burn_finish(); }
};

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
        while (messages.size() < 256 && burn_msgs_obtain(const_cast<char*>("ALL"),
                &code, text.data(), &os_error, severity) > 0) {
            Message message{severity, text.data(), code};
            char number[16];
            std::snprintf(number, sizeof(number), "0x%08x", static_cast<unsigned>(code));
            emit({{"event", "diagnostic"}, {"severity", message.severity},
                {"code", number}, {"message", message.text}});

            if (message.problem()) {
                if (problems_.size() == 6) problems_.erase(problems_.begin());
                problems_.push_back(message.severity + ": " + message.text);
            }
            messages.push_back(std::move(message));
        }
        return messages;
    }

    // The most recent problems libburn reported, for the error shown to the user.
    std::string reasons() const {
        if (problems_.empty()) return "libburn reported no reason";
        std::string joined;
        for (const auto& problem : problems_) joined += (joined.empty() ? "" : "; ") + problem;
        return joined;
    }

    // An exception may be unwinding: the messages explaining it must still leave.
    ~Journal() { try { forward(); } catch (...) {} }
};
struct Drive {
    burn_drive_info* info = nullptr;
    explicit Drive(const std::string& path) {
        require(burn_drive_scan_and_grab(&info, const_cast<char*>(path.c_str()), 0), "Cannot acquire recorder exclusively");
    }
    ~Drive() {
        if (info) { burn_drive_release(info[0].drive, 0); burn_drive_info_free(info); }
    }
    burn_drive* get() const { return info[0].drive; }
};
struct Descriptor {
    int fd;
    explicit Descriptor(const std::string& path) : fd(open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC)) {
        if (fd < 0) throw std::runtime_error("Cannot inspect recorder media");
    }
    ~Descriptor() { close(fd); }
};

std::string identity(const std::string& path) {
    auto name = std::filesystem::path(path).filename();
    auto location = std::filesystem::canonical(std::filesystem::path("/sys/class/block") / name);
    std::ifstream type(location / "device/type");
    int value = -1;
    type >> value;
    if (value != 5) throw std::runtime_error("The selected device is not an optical drive");
    return "linux:" + location.string();
}

std::string device_path(const std::string& id) {
    if (id.rfind("linux:/sys/devices/", 0) != 0) throw std::runtime_error("Invalid recorder identity");
    auto path = "/dev/" + std::filesystem::path(id.substr(6)).filename().string();
    if (identity(path) != id) throw std::runtime_error("The optical drive was replaced");
    struct stat st{};
    if (stat(path.c_str(), &st) || !S_ISBLK(st.st_mode))
        throw std::runtime_error("The recorder device is unavailable");
    return path;
}

std::string generation(const std::string& path) {
    Descriptor fd(path);
    // Same non-consuming media identity used by our Linux reading adapter.
    struct { std::int64_t timestamp; std::uint64_t flags; } timed{};
    std::uint64_t sequence = 0;
    if (ioctl(fd.fd, CDROM_DRIVE_STATUS, CDSL_CURRENT) != CDS_DISC_OK ||
        ioctl(fd.fd, 0x5396, &timed) < 0 || ioctl(fd.fd, _IOR(0x12,128,std::uint64_t), &sequence) < 0 || !sequence)
        throw std::runtime_error("Cannot confirm the inserted disc; Linux 5.16 or newer is required");
    return std::to_string(sequence) + ":" + std::to_string(timed.timestamp);
}

Json describe(const burn_drive_info& drive) {
    char path[BURN_DRIVE_ADR_LEN];
    require(burn_drive_d_get_adr(drive.drive, path), "Cannot identify recorder");
    return {{"identifier", identity(path)}, {"name", std::string(drive.vendor) + " " + drive.product}};
}

// Report what the drive says; null where it gives no answer. A constant here
// would present our expectation as a detected feature. libburn's own
// sao_block_types is such a constant: it is attributed to every burner unprobed.
Json capabilities(Drive& drive) {
    // Feature 002Eh (CD Mastering), byte 4: bit 5 is session-at-once, bit 0 is
    // recording of R-W subchannel data supplied with it, which is how CD-Text
    // reaches the lead-in. The feature is listed whether or not it is current
    // for the inserted disc.
    Json session_at_once = nullptr, cd_text = nullptr;
    unsigned char flags = 0, length = 0;
    unsigned char* data = nullptr;
    if (burn_drive_get_feature(drive.get(), 0x2e, &flags, &length, &data, nullptr) > 0 &&
            data && length >= 1) {
        session_at_once = (data[0] & 0x20) != 0;

        // A clear R-W bit has not been shown to rule CD-Text out, so only a
        // set bit is reported.
        if (data[0] & 1) cd_text = true;
    }
    std::free(data);

    // The cue sheet of a session-at-once write carries every index and pregap,
    // so both follow that mode. MMC has no capability bit for writing MCN or
    // ISRC through the cue sheet.
    Json codes = nullptr;
    bool simulation = drive.info[0].write_simulate != 0;
    return {{"cd_text", cd_text}, {"codes", codes},
        {"indices", session_at_once}, {"recorded_pregaps", session_at_once},
        {"negative_prefix", false}, {"simulation", simulation},
        {"capacity_test", simulation}};
}

std::string msf_text(int lba) {
    int minute = 0, second = 0, frame = 0;
    burn_lba_to_msf(lba, &minute, &second, &frame);
    char text[16];
    std::snprintf(text, sizeof(text), "%02d:%02d:%02d", minute, second, frame);
    return text;
}

// EAC's Display CD-R Information: disc status, recorded space, disc type and
// the ATIP lead-in that identifies the disc's manufacturer. Null where the
// drive gives no answer. `start` and `end` are the ATIP lead-in and lead-out.
Json details(Drive& drive, bool recordable, int start, int end) {
    Json result = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}, {"manufacturer", nullptr}};

    auto status = burn_disc_get_status(drive.get());
    if (status == BURN_DISC_BLANK) {
        result["status"] = "empty";
        result["used"] = 0;
    } else if (status == BURN_DISC_APPENDABLE || status == BURN_DISC_FULL) {
        result["status"] = status == BURN_DISC_FULL ? "finished" : "open";
        if (auto* disc = burn_drive_get_disc(drive.get())) {
            result["used"] = std::max(0, burn_disc_get_sectors(disc));
            burn_disc_free(disc);
        }
    }

    char type[80]{};
    char bar_code[9]{};
    unsigned int disc_id = 0;
    int application = 0, valid = 0;
    if (burn_disc_get_cd_info(drive.get(), type, &disc_id, bar_code, &application, &valid) > 0 &&
            (valid & 1) && type[0])
        result["disc_type"] = std::string(type);

    if (recordable && start < 0) {
        result["atip_lead_in"] = msf_text(start);
        int m_li = 0, s_li = 0, f_li = 0, m_lo = 0, s_lo = 0, f_lo = 0;
        burn_lba_to_msf(start, &m_li, &s_li, &f_li);
        burn_lba_to_msf(end, &m_lo, &s_lo, &f_lo);
        if (char* name = burn_guess_cd_manufacturer(m_li, s_li, f_li, m_lo, s_lo, f_lo, 0)) {
            result["manufacturer"] = std::string(name);
            std::free(name);
        }
    }
    return result;
}

Json inspect(Drive& drive, const std::string& path) {
    int profile = 0, start = 0, end = 0;
    char name[80];
    require(burn_disc_get_profile(drive.get(), &profile, name), "Cannot identify disc type");
    std::string kind = profile == 8 ? "CD-ROM" :
        profile == 9 ? "CD-R" : profile == 10 ? "CD-RW" : "Other";
    bool recordable = kind == "CD-R" || kind == "CD-RW";
    if (recordable) {
        require(burn_disc_read_atip(drive.get()), "Cannot read disc capacity");
        require(burn_drive_get_start_end_lba(drive.get(), &start, &end, 0), "Cannot read disc capacity");
    }
    burn_speed_descriptor* list = nullptr;
    burn_drive_get_speedlist(drive.get(), &list);
    std::set<int> speeds;
    for (auto* item = list; item; item = item->next)
        if (item->write_speed > 0 && item->source != 3) speeds.insert(item->write_speed);
    burn_drive_free_speedlist(&list);
    return {{"recorder", describe(drive.info[0])}, {"generation", generation(path)},
        {"kind", kind}, {"blank", burn_disc_get_status(drive.get()) == BURN_DISC_BLANK},
        {"erasable", burn_disc_erasable(drive.get()) != 0}, {"capacity", std::max(end, 0)},
        {"speeds", speeds}, {"capabilities", capabilities(drive)},
        {"details", details(drive, recordable, start, end)}};
}

// Silence for the simulated write of Test CD-R Capacity.
struct Silence {
    std::int64_t remaining, length;
};
int read_silence(burn_source* source, unsigned char* buffer, int bytes) {
    auto& silence = *static_cast<Silence*>(source->data);
    if (bytes < 0) return -1;
    auto count = static_cast<int>(std::min<std::int64_t>(bytes, silence.remaining));
    std::memset(buffer, 0, static_cast<std::size_t>(count));
    silence.remaining -= count;
    return count;
}
burn_source* silence_source(std::int64_t sectors) {
    auto data = std::make_unique<Silence>(Silence{sectors * 2352, sectors * 2352});
    auto* result = static_cast<burn_source*>(std::calloc(1, sizeof(burn_source)));
    if (!result) throw std::bad_alloc();
    result->refcount = 1;
    result->data = data.release();
    result->read = read_silence;
    result->get_size = [](burn_source* s) -> off_t { return static_cast<Silence*>(s->data)->length; };
    result->set_size = [](burn_source* s, off_t n) { return n == static_cast<Silence*>(s->data)->length ? 1 : 0; };
    result->free_data = [](burn_source* s) { delete static_cast<Silence*>(s->data); };
    return result;
}

struct Audio {
    PcmFile file;
    std::int64_t position, remaining, length;
    Audio(const Plan& plan, std::int64_t start, std::int64_t end)
        : file(plan), position((start + 150) * 2352), remaining((end - start) * 2352), length(remaining) {}
};
int read_audio(burn_source* source, unsigned char* buffer, int bytes) {
    auto& audio = *static_cast<Audio*>(source->data);
    try {
        if (bytes < 0) return -1;
        auto count = static_cast<int>(std::min<std::int64_t>(bytes, audio.remaining));
        audio.file.read(audio.position, reinterpret_cast<char*>(buffer), count);
        audio.remaining -= count;
        audio.position += count;
        return count;
    } catch (...) { return -1; }
}
burn_source* source(const Plan& plan, std::int64_t start, std::int64_t end) {
    auto data = std::make_unique<Audio>(plan, start, end);
    auto* result = static_cast<burn_source*>(std::calloc(1, sizeof(burn_source)));
    if (!result) throw std::bad_alloc();
    result->refcount = 1;
    result->data = data.release();
    result->read = read_audio;
    result->get_size = [](burn_source* s) -> off_t { return static_cast<Audio*>(s->data)->length; };
    result->set_size = [](burn_source* s, off_t n) { return n == static_cast<Audio*>(s->data)->length ? 1 : 0; };
    result->free_data = [](burn_source* s) { delete static_cast<Audio*>(s->data); };
    return result;
}

using Disc = std::unique_ptr<burn_disc, decltype(&burn_disc_free)>;
using Session = std::unique_ptr<burn_session, decltype(&burn_session_free)>;
using NativeTrack = std::unique_ptr<burn_track, decltype(&burn_track_free)>;
using Source = std::unique_ptr<burn_source, decltype(&burn_source_free)>;
using Options = std::unique_ptr<burn_write_opts, decltype(&burn_write_opts_free)>;

void text_value(burn_session* session, burn_track* track, int type, const std::string& value) {
    auto bytes = latin1(value);
    auto* payload = reinterpret_cast<unsigned char*>(bytes.data());
    int ok = track ? burn_track_set_cdtext(track, 0, type, nullptr, payload, bytes.size() + 1, 0) :
        burn_session_set_cdtext(session, 0, type, nullptr, payload, bytes.size() + 1, 0);
    require(ok, "Cannot preserve CD-Text");
}

const std::string& album_text(const Plan& plan, int type) {
    return type == 0x80 ? plan.title : type == 0x81 ? plan.performer :
        type == 0x83 ? plan.composer : plan.catalog;
}
const std::string& track_text(const Track& track, int type) {
    return type == 0x80 ? track.title : type == 0x81 ? track.performer :
        type == 0x83 ? track.composer : track.isrc;
}

// libburn writes packs for every type that has a payload, even an empty one.
// Name only the types this disc has text for, as the raw image writer does.
std::vector<int> text_types(const Plan& plan) {
    std::vector<int> types;
    if (!plan.has_text()) return types;
    for (int type : {0x80, 0x81, 0x83, 0x8e}) {
        bool used = !album_text(plan, type).empty();
        for (const auto& track : plan.tracks) used = used || !track_text(track, type).empty();
        if (used) types.push_back(type);
    }
    return types;
}

Disc layout(const Plan& plan) {
    Disc disc(burn_disc_create(), burn_disc_free);
    Session session(burn_session_create(), burn_session_free);
    if (!disc || !session) throw std::bad_alloc();
    require(burn_disc_add_session(disc.get(), session.get(), BURN_POS_END), "Cannot add session");
    const auto types = text_types(plan);
    for (int type : types) text_value(session.get(), nullptr, type, album_text(plan, type));
    for (const auto& item : plan.tracks) {
        NativeTrack track(burn_track_create(), burn_track_free);
        if (!track) throw std::bad_alloc();
        int flags = BURN_AUDIO | (item.copy ? BURN_COPY : 0) | (item.emphasis ? BURN_PREEMPHASIS : 0);
        burn_track_define_data(track.get(), 0, 0, 0, flags);
        // libburn supplies the mandatory silent -150..-1 prefix itself.
        auto start = std::max<std::int64_t>(item.start, 0);
        Source input(source(plan, start, item.end), burn_source_free);
        if (burn_track_set_source(track.get(), input.get()) != BURN_SOURCE_OK)
            throw std::runtime_error("Cannot attach prepared track audio");
        require(burn_track_set_index(track.get(), start < item.index_one ? 0 : 1, 0, 0), "Cannot set first index");
        if (start < item.index_one)
            require(burn_track_set_index(track.get(), 1, item.index_one - start, 0), "Cannot set recorded pregap");
        int index = 2;
        for (auto address : item.indices)
            require(burn_track_set_index(track.get(), index++, address - start, 0), "Cannot set track index");
        if (!item.isrc.empty()) {
            auto isrc = item.isrc;
            require(burn_track_set_isrc_string(track.get(), isrc.data(), 0), "Cannot set ISRC");
        }
        for (int type : types) text_value(session.get(), track.get(), type, track_text(item, type));
        require(burn_session_add_track(session.get(), track.get(), BURN_POS_END), "Cannot add track");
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
        if (phase == BURN_DRIVE_IDLE) break;

        if (state.track == last_track && state.sectors > 0) last_track_started = true;
        if (last_track_started && state.sector >= state.sectors) ++accepted_polls;
        else accepted_polls = 0;

        // Once all audio is with libburn, only the drive's own closing work
        // remains. Aborting then would discard a disc that is being completed,
        // and libburn would call the finished write a failure.
        bool closing = accepted_polls >= 2;
        if (cancelled.load() && !abort_sent) {
            if (!closing) {
                burn_drive_cancel(drive.get());
                abort_sent = true;
            } else if (!late_cancel_reported) {
                emit({{"event", "warning"}, {"message",
                    "Cancellation arrived after all audio had been written; the recorder is finishing the disc."}});
                late_cancel_reported = true;
            }
        }

        bool writing = phase == BURN_DRIVE_WRITING || phase == BURN_DRIVE_WRITING_LEADIN ||
            phase == BURN_DRIVE_WRITING_PREGAP;
        bool finishing = closing || phase == BURN_DRIVE_CLOSING_TRACK ||
            phase == BURN_DRIVE_CLOSING_SESSION || phase == BURN_DRIVE_WRITING_LEADOUT;
        const char* stage = abort_sent ? "Cancelling" : finishing ? "Finishing disc" :
            writing ? "Writing" : "Checking recorder";

        // libburn counts sectors within the current track, from that track's
        // first address. Report the position on the whole disc.
        std::int64_t done = 0;
        if (finishing) done = plan.lead_out;
        else if (phase == BURN_DRIVE_WRITING && state.sectors > 0)
            done = std::clamp<std::int64_t>(
                static_cast<std::int64_t>(state.start_sector) + state.sector, 0, plan.lead_out);
        progress(stage, done, plan.lead_out, std::max(0, state.track) + 1);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }

    journal.forward();
    if (!burn_drive_wrote_well(drive.get())) {
        if (abort_sent) throw Cancelled();
        throw std::runtime_error("The recorder did not complete writing: " + journal.reasons());
    }
}

void wait_erase(Drive& drive, Journal& journal) {
    bool cancel_reported = false;
    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        journal.forward();
        if (phase == BURN_DRIVE_IDLE) break;

        // A blank command cannot be interrupted, and libburn does not try.
        // Marking it cancelled would only mislabel an erase that completes.
        if (cancelled.load() && !cancel_reported) {
            emit({{"event", "warning"}, {"message",
                "Erasing cannot be interrupted; the recorder is completing it."}});
            cancel_reported = true;
        }
        progress("Erasing", std::max(0, state.sector), std::max(0, state.sectors));
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }

    journal.forward();
    if (!burn_drive_wrote_well(drive.get()))
        throw std::runtime_error("The recorder did not complete erasing: " + journal.reasons());
}
} // namespace

Json platform_discover() {
    Library library;
    burn_drive_info* info = nullptr;
    unsigned count = 0;
    int status;
    do {
        status = burn_drive_scan(&info, &count);
        if (!status) std::this_thread::sleep_for(std::chrono::milliseconds(100));
    } while (!status);
    require(status, "Recorder discovery failed");
    std::unique_ptr<burn_drive_info, decltype(&burn_drive_info_free)> owner(info, burn_drive_info_free);
    Json result = Json::array();
    for (unsigned i = 0; i < count; ++i)
        if (info[i].write_cdr || info[i].write_cdrw) result.push_back(describe(info[i]));
    return result;
}

Json platform_inspect(const std::string& identifier) {
    Library library;
    auto path = device_path(identifier);
    Drive drive(path);
    return inspect(drive, path);
}

void platform_validate(const Plan& plan) {
    Library library;
    layout(plan);
}

Json platform_text_packs(const Plan& plan) {
    Library library;
    auto disc = layout(plan);
    int sessions = 0;
    auto** session = burn_disc_get_sessions(disc.get(), &sessions);
    if (!session || sessions != 1) throw std::runtime_error("Cannot read the authored session");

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

std::string platform_write(const Json& request, const Plan& plan) {
    Library library;
    Journal journal;
    auto disc = layout(plan);
    auto path = device_path(text(request, "device"));
    Drive drive(path);
    check_media(inspect(drive, path), request, &plan);
    Options options(burn_write_opts_new(drive.get()), burn_write_opts_free);
    if (!options) throw std::bad_alloc();
    require(burn_write_opts_set_write_type(options.get(), BURN_WRITE_SAO, BURN_BLOCK_SAO), "Session-at-once writing is unavailable");
    require(burn_write_opts_set_simulate(options.get(), request.at("simulate").get<bool>()), "Test writing is unavailable");
    burn_write_opts_set_multi(options.get(), 0);
    burn_write_opts_set_force(options.get(), 0);
    burn_write_opts_set_underrun_proof(options.get(), 1);
    if (!plan.catalog.empty()) {
        auto catalog = plan.catalog;
        burn_write_opts_set_mediacatalog(options.get(), reinterpret_cast<unsigned char*>(catalog.data()));
        burn_write_opts_set_has_mediacatalog(options.get(), 1);
    }
    // Plain SET CD SPEED, as cdrskin sends it. Reading stays at the drive's
    // maximum so the read-back that follows is not left at 1x; a write rate of
    // zero selects the maximum. A drive that refuses the command chooses its
    // own speed: that is reported, and is no reason to abandon the burn.
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    journal.forward();
    burn_drive_set_speed(drive.get(), 0, static_cast<int>(speed));
    for (const auto& message : journal.forward())
        if (message.refused_command())
            emit({{"event", "warning"}, {"message",
                "The recorder did not accept the writing speed and will choose its own. " + message.text}});
    char reasons[BURN_REASONS_LEN]{};
    if (burn_precheck_write(options.get(), disc.get(), reasons, 0) <= 0)
        throw std::runtime_error(std::string("Recorder cannot write this layout: ") + reasons);
    check_cancel();
    burn_disc_write(options.get(), disc.get());
    wait_write(drive, journal, plan);
    return completed_generation([&] { return generation(path); });
}

// EAC's Test CD-R Capacity: a simulated (laser off) session-at-once write of
// silence, allowed past the nominal capacity. Where the drive stops accepting
// it is the disc's real capacity. Nothing is recorded, so it can be cancelled.
Json platform_capacity(const Json& request) {
    Library library;
    Journal journal;
    auto path = device_path(text(request, "device"));
    Drive drive(path);
    auto media = inspect(drive, path);
    if (media.at("generation") != request.at("generation"))
        throw std::runtime_error("The disc was removed or replaced; inspect it again");
    if ((media.at("kind") != "CD-R" && media.at("kind") != "CD-RW") || !media.at("blank").get<bool>())
        throw std::runtime_error("Insert a blank CD-R or CD-RW to test its capacity");
    if (!drive.info[0].write_simulate)
        throw std::runtime_error("This recorder cannot simulate writing");
    auto sectors = integer(request, "sectors", 300, 99 * 60 * 75);

    Disc disc(burn_disc_create(), burn_disc_free);
    Session session(burn_session_create(), burn_session_free);
    NativeTrack track(burn_track_create(), burn_track_free);
    if (!disc || !session || !track) throw std::bad_alloc();
    require(burn_disc_add_session(disc.get(), session.get(), BURN_POS_END), "Cannot add session");
    burn_track_define_data(track.get(), 0, 0, 0, BURN_AUDIO);
    Source input(silence_source(sectors), burn_source_free);
    if (burn_track_set_source(track.get(), input.get()) != BURN_SOURCE_OK)
        throw std::runtime_error("Cannot attach the test audio");
    require(burn_session_add_track(session.get(), track.get(), BURN_POS_END), "Cannot add track");

    Options options(burn_write_opts_new(drive.get()), burn_write_opts_free);
    if (!options) throw std::bad_alloc();
    require(burn_write_opts_set_write_type(options.get(), BURN_WRITE_SAO, BURN_BLOCK_SAO), "Session-at-once writing is unavailable");
    // Only a simulation may run here: a real write past the capacity would
    // ruin the disc.
    require(burn_write_opts_set_simulate(options.get(), 1), "Test writing is unavailable");
    burn_write_opts_set_multi(options.get(), 0);
    burn_write_opts_set_underrun_proof(options.get(), 1);
    // libburn 1.5.6 and later let a forced write exceed the announced capacity.
    burn_write_opts_set_force(options.get(), 1);
    burn_drive_set_speed(drive.get(), 0, static_cast<int>(integer(request, "speed_kbps", 0, 1000000)));
    char reasons[BURN_REASONS_LEN]{};
    if (burn_precheck_write(options.get(), disc.get(), reasons, 0) <= 0)
        throw std::runtime_error(std::string("Recorder cannot simulate this write: ") + reasons);

    check_cancel();
    burn_disc_write(options.get(), disc.get());
    std::int64_t reached = 0;
    bool abort_sent = false;
    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        journal.forward();
        if (phase == BURN_DRIVE_IDLE) break;
        if (cancelled.load() && !abort_sent) {
            burn_drive_cancel(drive.get());
            abort_sent = true;
        }
        if (phase == BURN_DRIVE_WRITING && state.sectors > 0)
            reached = std::max<std::int64_t>(reached,
                std::clamp<std::int64_t>(static_cast<std::int64_t>(state.start_sector) + state.sector, 0, sectors));
        progress(abort_sent ? "Cancelling" : "Testing capacity", reached, sectors);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    journal.forward();
    bool complete = burn_drive_wrote_well(drive.get()) != 0;
    if (abort_sent && !complete) throw Cancelled();
    return {{"reached", complete ? sectors : reached}, {"complete", complete}};
}

void platform_erase(const Json& request) {
    Library library;
    Journal journal;
    auto path = device_path(text(request, "device"));
    Drive drive(path);
    check_media(inspect(drive, path), request, nullptr);
    check_cancel();
    // A fast blank erases the table of contents only, as EAC's Quick Erase.
    burn_disc_erase(drive.get(), request.at("quick").get<bool>() ? 1 : 0);
    wait_erase(drive, journal);
}
} // namespace oac
