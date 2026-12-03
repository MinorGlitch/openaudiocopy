#pragma once

#include <atomic>
#include <cstdint>
#include <fstream>
#include <functional>
#include <stdexcept>
#include <string>
#include <vector>
#include <nlohmann/json.hpp>

namespace oac {
using Json = nlohmann::json;

struct Cancelled : std::runtime_error {
    Cancelled() : std::runtime_error("Cancelled") {}
};

extern std::atomic<bool> cancelled;
void check_cancel();
void emit(const Json& event);
void progress(const std::string& stage, std::int64_t done = 0,
              std::int64_t total = 0, int track = 0);
std::string completed_generation(const std::function<std::string()>& read_generation);

struct Track {
    int number;
    std::int64_t start, index_one, end;
    std::vector<std::int64_t> indices;
    std::string title, performer, composer, isrc;
    bool emphasis, copy;
};

struct Plan {
    std::string pcm;
    std::int64_t lead_out;
    std::vector<Track> tracks;
    std::string title, performer, composer, catalog;
    bool has_text() const;
    bool has_codes() const;
};

Plan parse_plan(const Json& input);
void validate_pcm(const Plan& plan);
void check_media(const Json& media, const Json& request, const Plan* plan);
std::int64_t integer(const Json& object, const char* key,
                     std::int64_t low, std::int64_t high);
std::string text(const Json& object, const char* key, std::size_t limit = 4096);
std::string latin1(const std::string& utf8);

// All native callbacks read this checked, bounded file. No Python callback is
// involved in keeping the recorder's audio buffer supplied.
class PcmFile {
    std::ifstream stream_;
    std::int64_t length_;
public:
    explicit PcmFile(const Plan& plan);
    void read(std::int64_t position, char* destination, std::size_t bytes);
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
} // namespace oac
