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
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <set>
#include <thread>

namespace oac {
using namespace burn;
namespace {
void require(int result, const char* operation) {
    if (result <= 0) throw std::runtime_error(std::string("libburn: ") + operation);
}
struct Library {
    Library() {
        require(burn_initialize(), "Cannot initialize");
        burn_msgs_set_severities(const_cast<char*>("ALL"), const_cast<char*>("NEVER"), const_cast<char*>("OAC"));
    }
    ~Library() { burn_finish(); }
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

Json inspect(Drive& drive, const std::string& path) {
    int profile = 0, start = 0, end = 0;
    char name[80];
    require(burn_disc_get_profile(drive.get(), &profile, name), "Cannot identify disc type");
    std::string kind = profile == 8 ? "CD-ROM" :
        profile == 9 ? "CD-R" : profile == 10 ? "CD-RW" : "Other";
    if (kind == "CD-R" || kind == "CD-RW") {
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
        {"speeds", speeds}, {"capabilities", {{"cd_text", true}, {"codes", true},
            {"indices", true}, {"recorded_pregaps", true}, {"negative_prefix", false},
            {"simulation", drive.info[0].write_simulate != 0}}}};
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

Disc layout(const Plan& plan) {
    Disc disc(burn_disc_create(), burn_disc_free);
    Session session(burn_session_create(), burn_session_free);
    if (!disc || !session) throw std::bad_alloc();
    require(burn_disc_add_session(disc.get(), session.get(), BURN_POS_END), "Cannot add session");
    if (plan.has_text()) {
        text_value(session.get(), nullptr, 0x80, plan.title);
        text_value(session.get(), nullptr, 0x81, plan.performer);
        text_value(session.get(), nullptr, 0x83, plan.composer);
        text_value(session.get(), nullptr, 0x8e, plan.catalog);
    }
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
        if (plan.has_text()) {
            text_value(session.get(), track.get(), 0x80, item.title);
            text_value(session.get(), track.get(), 0x81, item.performer);
            text_value(session.get(), track.get(), 0x83, item.composer);
            text_value(session.get(), track.get(), 0x8e, item.isrc);
        }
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

void wait(Drive& drive, bool erasing) {
    bool abort_sent = false;
    for (;;) {
        burn_progress state{};
        auto phase = burn_drive_get_status(drive.get(), &state);
        if (phase == BURN_DRIVE_IDLE) break;
        if (cancelled.load() && !abort_sent) { burn_drive_cancel(drive.get()); abort_sent = true; }
        progress(abort_sent ? "Cancelling" : erasing ? "Erasing" :
            phase == BURN_DRIVE_WRITING ? "Writing" : "Finishing disc",
            std::max(0, state.sector), std::max(0, state.sectors), state.track + 1);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    if (!burn_drive_wrote_well(drive.get())) {
        if (abort_sent) throw Cancelled();
        throw std::runtime_error("libburn did not complete the disc operation");
    }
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

std::string platform_write(const Json& request, const Plan& plan) {
    Library library;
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
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    require(burn_drive_set_speed_exact(drive.get(), -1, speed ? speed : 0), "Cannot set writing speed");
    char reasons[BURN_REASONS_LEN]{};
    if (burn_precheck_write(options.get(), disc.get(), reasons, 0) <= 0)
        throw std::runtime_error(std::string("Recorder cannot write this layout: ") + reasons);
    check_cancel();
    burn_disc_write(options.get(), disc.get());
    wait(drive, false);
    return completed_generation([&] { return generation(path); });
}

void platform_erase(const Json& request) {
    Library library;
    auto path = device_path(text(request, "device"));
    Drive drive(path);
    check_media(inspect(drive, path), request, nullptr);
    check_cancel();
    burn_disc_erase(drive.get(), 0);
    wait(drive, true);
}
} // namespace oac
