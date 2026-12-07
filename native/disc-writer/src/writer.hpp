#pragma once

#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <string>
#include <vector>

namespace oac {
using Json = nlohmann::json;

// Runs cleanup whose failure must not replace the error already being handled,
// such as releasing a tray lock while an exception unwinds.
template <typename Cleanup>
void best_effort(Cleanup cleanup) noexcept {
    try {
        cleanup();
    } catch (...) {  // NOLINT(bugprone-empty-catch): the original outcome is reported instead.
    }
}

struct Cancelled : std::runtime_error {
    Cancelled() : std::runtime_error("Cancelled") {}
};

extern std::atomic<bool> cancelled;
void check_cancel();
void emit(const Json& event);
// buffer is how full the recorder's buffer is in percent, or -1 when unknown.
void progress(const std::string& stage, std::int64_t done = 0, std::int64_t total = 0,
    int track = 0, int buffer = -1);
std::string completed_generation(const std::function<std::string()>& read_generation);

// CD layout constants, in sectors. Addresses count 75 sectors a second;
// minute:second:frame times wrap at 100 minutes, and no audio CD address
// passes 99 minutes.
constexpr std::int64_t sectors_per_minute = std::int64_t{60} * 75;
constexpr std::int64_t msf_cycle = 100 * sectors_per_minute;
constexpr std::int64_t last_address = 99 * sectors_per_minute;
constexpr std::int64_t session_pregap = 150;
constexpr std::int64_t later_lead_in = 4500;
constexpr std::int64_t first_lead_out = 6750;
constexpr std::int64_t later_lead_out = 2250;
constexpr std::int64_t shortest_track = 300;
constexpr std::int64_t sector_bytes = 2352;

// Where a session goes. The first session's program area starts at -150 with
// the first track's pregap; a later one after the previous lead-out and its
// own lead-in, which the drive reports.
struct Session {
    std::int64_t program = -session_pregap;
    int first_track = 1;
    int number = 1;
    bool first() const { return number == 1; }
    std::int64_t lead_in() const { return program - later_lead_in; }
    std::int64_t lead_out_sectors() const { return first() ? first_lead_out : later_lead_out; }
};

struct Track {
    int number;
    std::int64_t start, index_one, end;
    std::vector<std::int64_t> indices;
    std::string title, performer, composer, isrc;
    bool emphasis, copy;
    bool is_short() const { return end - index_one < shortest_track; }
};

struct Plan {
    std::string pcm;
    // Test CD-R Capacity's track of silence, which has no prepared audio. A
    // request never sets it.
    bool silence = false;
    Session session;
    std::int64_t lead_out;
    std::vector<Track> tracks;
    std::string title, performer, composer, catalog;
    bool has_text() const;
    bool has_codes() const;
    bool has_short_tracks() const;
    int last_track() const { return tracks.back().number; }
    // The end of the session's lead-out.
    std::int64_t end() const { return lead_out + session.lead_out_sectors(); }
};

// CD-Text pack types, and the album's or a track's value for each.
constexpr int text_title = 0x80, text_performer = 0x81, text_composer = 0x83, text_codes = 0x8e;
constexpr int text_pack_types[] = {text_title, text_performer, text_composer, text_codes};
const std::string& album_text(const Plan& plan, int type);
const std::string& track_text(const Track& track, int type);
// The types this disc has CD-Text for; an empty type is not written.
std::vector<int> text_types(const Plan& plan);

Plan parse_plan(const Json& input);
void validate_pcm(const Plan& plan);
// Whether the session's first two seconds, before its first track's INDEX 01
// in the first session, hold only silence.
bool prefix_is_silent(const Plan& plan);
// Whether the session's lead-out starts past the disc's nominal capacity.
bool past_capacity(const Json& media, const Plan& plan);
void check_media(const Json& media, const Json& request, const Plan* plan);
std::int64_t integer(const Json& object, const char* key, std::int64_t low, std::int64_t high);
std::string text(const Json& object, const char* key, std::size_t limit = 4096);
std::string latin1(const std::string& utf8);
// A path given as UTF-8 text, as requests carry them.
inline std::filesystem::path utf8_path(const std::string& value) {
    return std::filesystem::path(std::u8string(value.begin(), value.end()));
}

// All native callbacks read this checked, bounded file. No Python callback is
// involved in keeping the recorder's audio buffer supplied.
// The file holds the session from its first track's pregap to the lead-out.
class PcmFile {
    std::ifstream stream_;
    std::int64_t origin_, length_;
    bool silence_;

public:
    explicit PcmFile(const Plan& plan);
    void read(std::int64_t position, char* destination, std::size_t bytes);
    // Whole sectors at their disc address.
    void read_sectors(std::int64_t sector, std::int64_t count, char* destination);
};

#ifdef __linux__
// Offline format probe: the CD-Text packs libburn would write to the lead-in.
Json platform_text_packs(const Plan& plan);
#endif

Json platform_discover();
void platform_validate(const Plan& plan);
Json platform_inspect(const std::string& device);
std::string platform_write(const Json& request, const Plan& plan);
void platform_erase(const Json& request);
Json platform_capacity(const Json& request);
}  // namespace oac
