#include "writer.hpp"
#include <algorithm>
#include <filesystem>
#include <iostream>
#include <mutex>
#include <regex>

namespace oac {
std::atomic<bool> cancelled{false};
// Signal handlers set this flag, which is only safe for a lock-free atomic.
static_assert(std::atomic<bool>::is_always_lock_free, "cancellation flag must be lock-free");
namespace {
std::mutex output_mutex;
}  // namespace

void check_cancel() {
    if (cancelled.load()) {
        throw Cancelled();
    }
}

void emit(const Json& event) {
    std::lock_guard<std::mutex> guard(output_mutex);
    // Device and library text is not guaranteed to be UTF-8. Replace what is
    // not, rather than throw from a status loop that still owns the recorder.
    // Events are best-effort once the parent is gone. A failed write leaves the
    // stream failed, so later events are dropped; it neither throws out of a
    // recorder loop nor cancels the burn that loop is completing.
    if (std::cout) {
        std::cout << event.dump(-1, ' ', false, Json::error_handler_t::replace) << '\n'
                  << std::flush;
    }
}

void progress(
    const std::string& stage, std::int64_t done, std::int64_t total, int track, int buffer) {
    Json event = {{"event", "progress"}, {"stage", stage}, {"completed", done}, {"total", total},
        {"track", track}};
    if (buffer >= 0) {
        event["buffer"] = std::min(buffer, 100);
    }
    emit(event);
}

std::string completed_generation(const std::function<std::string()>& read_generation) {
    try {
        return read_generation();
    } catch (const std::exception& error) {
        // Finalization already succeeded. Identity/readiness failure must not
        // relabel a written disc as failed or enable an unchecked automatic eject.
        emit({{"event", "warning"},
            {"message",
                std::string("Could not confirm the written disc's insertion: ") + error.what()}});
        return {};
    }
}

std::int64_t integer(const Json& object, const char* key, std::int64_t low, std::int64_t high) {
    const auto& value = object.at(key);
    if (!value.is_number_integer()) {
        throw std::runtime_error("Invalid integer field");
    }
    // Bounds are checked before conversion so unsigned JSON cannot wrap.
    if (value < low || value > high) {
        throw std::runtime_error("Integer field out of range");
    }
    return value.get<std::int64_t>();
}

std::string text(const Json& object, const char* key, std::size_t limit) {
    auto value = object.at(key).get<std::string>();
    if (value.size() > limit || std::any_of(value.begin(), value.end(),
                                    [](unsigned char c) { return c < 32 || c == 127; })) {
        throw std::runtime_error("Invalid text field");
    }
    return value;
}

bool Plan::has_text() const {
    if (!title.empty() || !performer.empty() || !composer.empty()) {
        return true;
    }
    for (const auto& t : tracks) {
        if (!t.title.empty() || !t.performer.empty() || !t.composer.empty()) {
            return true;
        }
    }
    return false;
}

std::string latin1(const std::string& value) {
    std::string result;
    for (std::size_t i = 0; i < value.size(); ++i) {
        auto c = static_cast<unsigned char>(value[i]);
        if (c < 0x80) {
            result.push_back(static_cast<char>(c));
        } else if ((c == 0xc2 || c == 0xc3) && i + 1 < value.size()) {
            auto next = static_cast<unsigned char>(value[++i]);
            if ((next & 0xc0) != 0x80) {
                throw std::runtime_error("Invalid CD-Text encoding");
            }
            result.push_back(static_cast<char>(((c & 3) << 6) | (next & 63)));
        } else {
            throw std::runtime_error("CD-Text contains characters outside ISO-8859-1");
        }
    }
    return result;
}

bool Plan::has_codes() const {
    if (!catalog.empty()) {
        return true;
    }
    for (const auto& t : tracks) {
        if (!t.isrc.empty()) {
            return true;
        }
    }
    return false;
}

bool Plan::has_short_tracks() const {
    return std::any_of(tracks.begin(), tracks.end(), [](const Track& t) { return t.is_short(); });
}

const std::string& album_text(const Plan& plan, int type) {
    switch (type) {
        case text_title:
            return plan.title;
        case text_performer:
            return plan.performer;
        case text_composer:
            return plan.composer;
        default:
            return plan.catalog;
    }
}

const std::string& track_text(const Track& track, int type) {
    switch (type) {
        case text_title:
            return track.title;
        case text_performer:
            return track.performer;
        case text_composer:
            return track.composer;
        default:
            return track.isrc;
    }
}

std::vector<int> text_types(const Plan& plan) {
    std::vector<int> types;
    if (!plan.has_text()) {
        return types;
    }
    for (int type : text_pack_types) {
        bool used = !album_text(plan, type).empty();
        for (const auto& track : plan.tracks) {
            used = used || !track_text(track, type).empty();
        }
        if (used) {
            types.push_back(type);
        }
    }
    return types;
}

namespace {

Session parse_session(const Json& input) {
    Session session;
    session.number = static_cast<int>(integer(input, "number", 1, 99));
    session.first_track = static_cast<int>(integer(input, "first_track", 1, 99));
    session.program = integer(input, "program", -session_pregap, last_address);
    if (session.first() != (session.program == -session_pregap)) {
        throw std::runtime_error("Only the first session starts at sector -150");
    }
    return session;
}
}  // namespace

Plan parse_plan(const Json& input) {
    Plan plan;
    plan.pcm = text(input, "pcm", 32768);
    if (plan.pcm.empty()) {
        throw std::runtime_error("The prepared disc audio is missing");
    }
    plan.session = parse_session(input.at("session"));
    // Tracks under the standard's four seconds only when the user accepted them.
    const bool short_tracks = input.at("short_tracks").get<bool>();
    const std::int64_t shortest = short_tracks ? 1 : shortest_track;
    plan.lead_out = integer(input, "lead_out", plan.session.program + shortest, last_address);
    plan.title = text(input, "title");
    plan.performer = text(input, "performer");
    plan.composer = text(input, "composer");
    plan.catalog = text(input, "catalog", 13);
    if (!plan.catalog.empty() && !std::regex_match(plan.catalog, std::regex("[0-9]{13}"))) {
        throw std::runtime_error("Invalid media catalog number");
    }
    const auto& tracks = input.at("tracks");
    if (!tracks.is_array() || tracks.empty() ||
        plan.session.first_track + static_cast<std::int64_t>(tracks.size()) - 1 > 99) {
        throw std::runtime_error("Invalid track list");
    }
    std::int64_t cursor = plan.session.program;
    for (const auto& value : tracks) {
        Track t;
        t.number = plan.session.first_track + static_cast<int>(plan.tracks.size());
        t.start = integer(value, "start", plan.session.program, plan.lead_out);
        t.index_one = integer(value, "index_one", 0, plan.lead_out);
        t.end = integer(value, "end", 0, plan.lead_out);
        if (t.start != cursor || t.index_one < t.start || t.end - t.index_one < shortest) {
            throw std::runtime_error("Track boundaries do not form a valid audio CD");
        }
        auto previous = t.index_one;
        const auto& indices = value.at("indices");
        if (!indices.is_array() || indices.size() > 98) {
            throw std::runtime_error("Invalid track indices");
        }
        for (const auto& index : indices) {
            Json item = {{"index", index}};
            auto position = integer(item, "index", previous + 1, t.end - 1);
            t.indices.push_back(position);
            previous = position;
        }
        t.title = text(value, "title");
        t.performer = text(value, "performer");
        t.composer = text(value, "composer");
        t.isrc = text(value, "isrc", 12);
        if (!t.isrc.empty() &&
            !std::regex_match(t.isrc, std::regex("[A-Z]{2}[A-Z0-9]{3}[0-9]{7}"))) {
            throw std::runtime_error("Invalid track ISRC");
        }
        t.emphasis = value.at("pre_emphasis").get<bool>();
        t.copy = value.at("copy_permitted").get<bool>();
        cursor = t.end;
        plan.tracks.push_back(std::move(t));
    }
    if (cursor != plan.lead_out) {
        throw std::runtime_error("Incorrect lead-out position");
    }
    if (plan.end() > msf_cycle) {
        throw std::runtime_error("The session's lead-out exceeds the CD address range");
    }
    return plan;
}

PcmFile::PcmFile(const Plan& plan)
    : origin_(plan.session.program), length_((plan.lead_out - plan.session.program) * sector_bytes),
      silence_(plan.silence) {
    if (silence_) {
        return;
    }
    stream_.open(utf8_path(plan.pcm), std::ios::binary);
    if (!stream_) {
        throw std::runtime_error("Cannot open prepared disc audio");
    }
    stream_.seekg(0, std::ios::end);
    if (stream_.tellg() != length_) {
        throw std::runtime_error("Prepared disc audio has changed length");
    }
}

void PcmFile::read(std::int64_t position, char* destination, std::size_t bytes) {
    if (position < 0 || position > length_ ||
        bytes > static_cast<std::uint64_t>(length_ - position)) {
        throw std::runtime_error("Recorder requested audio outside the prepared disc");
    }
    if (silence_) {
        std::fill_n(destination, bytes, '\0');
        return;
    }
    stream_.clear();
    stream_.seekg(position);
    stream_.read(destination, static_cast<std::streamsize>(bytes));
    if (stream_.gcount() != static_cast<std::streamsize>(bytes)) {
        throw std::runtime_error("Cannot read complete prepared disc audio");
    }
}

void PcmFile::read_sectors(std::int64_t sector, std::int64_t count, char* destination) {
    read((sector - origin_) * sector_bytes, destination,
        static_cast<std::size_t>(count * sector_bytes));
}

void validate_pcm(const Plan& plan) {
    PcmFile source(plan);
}

bool prefix_is_silent(const Plan& plan) {
    PcmFile source(plan);
    std::vector<char> prefix(session_pregap * sector_bytes);
    source.read_sectors(plan.session.program, session_pregap, prefix.data());
    return std::all_of(prefix.begin(), prefix.end(), [](char c) { return c == 0; });
}

namespace {
// A capability is boolean when the recorder answered and null when it did not.
// Only a reported absence refuses a layout; an unanswered feature is attempted.
bool reported(const Json& capabilities, const char* name, bool expected) {
    const auto& value = capabilities.at(name);
    if (!value.is_boolean() && !value.is_null()) {
        throw std::runtime_error("Invalid recorder capability");
    }
    return value.is_boolean() && value.get<bool>() == expected;
}
}  // namespace

bool past_capacity(const Json& media, const Plan& plan) {
    return integer(media, "capacity", 0, 1000000) < plan.lead_out;
}

void check_media(const Json& media, const Json& request, const Plan* plan) {
    check_cancel();
    if (media.at("generation") != request.at("generation")) {
        throw std::runtime_error("The disc was removed or replaced; inspect it again");
    }
    if (!plan) {
        if (media.at("kind") != "CD-RW" || !media.at("erasable").get<bool>()) {
            throw std::runtime_error("Choose an erasable CD-RW");
        }
        return;
    }
    if (media.at("kind") != "CD-R" && media.at("kind") != "CD-RW") {
        throw std::runtime_error("Choose a CD-R or CD-RW");
    }
    if (plan->session.first() != media.at("blank").get<bool>()) {
        throw std::runtime_error("The disc changed; inspect it again");
    }
    const auto& caps = media.at("capabilities");
    if (plan->has_short_tracks() && reported(caps, "short_tracks", false)) {
        throw std::runtime_error("This recorder cannot write tracks shorter than 4 seconds");
    }
    if (!plan->session.first() && !reported(caps, "append_session", true)) {
        throw std::runtime_error("This recorder cannot add a session to this disc");
    }
    if (request.at("leave_open").get<bool>() && reported(caps, "leave_open", false)) {
        throw std::runtime_error("This recorder cannot leave the CD open");
    }
    if (!prefix_is_silent(*plan) && !reported(caps, "negative_prefix", true)) {
        throw std::runtime_error("This recorder cannot write audio before sector zero");
    }
    if (past_capacity(media, *plan)) {
        if (!request.at("overburn").get<bool>()) {
            throw std::runtime_error("The project exceeds this disc's capacity");
        }
        if (!reported(caps, "overburn", true)) {
            throw std::runtime_error("This recorder cannot write past the disc's capacity");
        }
        // Past the nominal capacity there is no room for another session.
        if (request.at("leave_open").get<bool>()) {
            throw std::runtime_error("A CD written past its capacity cannot be left open");
        }
    }
    // A test write runs only on a recorder that positively reports it; anything
    // less could fall through to a real burn.
    if (request.at("simulate").get<bool>() && !reported(caps, "simulation", true)) {
        throw std::runtime_error("This recorder cannot simulate this write");
    }
    if (plan->has_text() && reported(caps, "cd_text", false)) {
        throw std::runtime_error("This recorder cannot write the project's CD-Text");
    }
    if (plan->has_codes() && reported(caps, "codes", false)) {
        throw std::runtime_error("This recorder cannot write the project's MCN or ISRC");
    }
    for (const auto& track : plan->tracks) {
        if (!track.indices.empty() && reported(caps, "indices", false)) {
            throw std::runtime_error("This recorder cannot write additional indices");
        }
    }
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    if (speed && std::find(media.at("speeds").begin(), media.at("speeds").end(), speed) ==
                     media.at("speeds").end()) {
        throw std::runtime_error("The selected writing speed is unavailable");
    }
}
}  // namespace oac
