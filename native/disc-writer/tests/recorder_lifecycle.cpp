#include "writer.hpp"
#include <chrono>
#include <filesystem>
#include <thread>

// Link the production entry point and protocol to a recorder that owns no
// hardware. The journal survives process exit, including a fatal signal.
namespace oac {
namespace {
class Recorder {
    std::ofstream journal_;

public:
    explicit Recorder(const Json& request) : journal_(utf8_path(text(request, "journal"))) {
        if (!journal_) {
            throw std::runtime_error("Cannot open test journal");
        }
        record("active");
    }
    ~Recorder() { record("cleanup"); }
    void record(const char* state) { journal_ << state << '\n' << std::flush; }
};

void run(const Json& request, bool abortable) {
    {
        Recorder recorder(request);
        const auto release = utf8_path(text(request, "release"));
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
        const auto stage = abortable ? "Writing" : "Erasing";
        progress(stage);

        // The parent first closes the intended pipe, then releases the loop.
        // Keep stdin open in the stdout-only case to isolate output failure.
        while (!std::filesystem::exists(release)) {
            if (std::chrono::steady_clock::now() >= deadline) {
                throw std::runtime_error("Test parent did not release recorder");
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }

        // Keep reporting progress, as a burn does, until cancellation arrives.
        // Where the parent sent none, a grace period passes instead: a closed
        // pipe must not turn into a cancellation within it.
        const bool expect_cancel = request.at("expect_cancel").get<bool>();
        const auto grace = expect_cancel
                               ? deadline
                               : std::chrono::steady_clock::now() + std::chrono::milliseconds(300);
        while (!cancelled.load() && std::chrono::steady_clock::now() < grace) {
            progress(stage);
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        if (expect_cancel && !cancelled.load()) {
            throw std::runtime_error("Recorder did not receive cancellation");
        }
        if (cancelled.load()) {
            recorder.record(abortable ? "abort requested" : "erase continues");
        }

        // Progress must remain safe while a burn completes, an abort settles or
        // a non-abortable erase finishes. Returning or throwing at the first
        // failed emit skips this.
        for (int step = 1; step <= 3; ++step) {
            progress(abortable && cancelled.load() ? "Cancelling" : stage, step, 3);
            recorder.record("settling");
        }
        recorder.record("settled");
    }
    if (abortable) {
        check_cancel();
    }
}
}  // namespace

#ifdef __linux__
Json platform_text_packs(const Plan&) {
    return Json::array();
}
#endif
Json platform_discover() {
    return Json::array();
}
Json platform_inspect(const std::string&) {
    return Json::object();
}
void platform_validate(const Plan&) {}
std::string platform_write(const Json& request, const Plan&) {
    run(request, true);
    return completed_generation([&]() -> std::string {
        if (request.value("generation_failure", false)) {
            throw std::runtime_error("Injected insertion query failure");
        }
        return "fixture-insertion";
    });
}
void platform_erase(const Json& request) {
    run(request, false);
}
Json platform_capacity(const Json&) {
    return Json::object();
}
}  // namespace oac
