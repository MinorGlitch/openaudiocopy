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
    explicit Recorder(const Json& request)
        : journal_(std::filesystem::u8path(text(request, "journal"))) {
        if (!journal_) throw std::runtime_error("Cannot open test journal");
        record("active");
    }
    ~Recorder() { record("cleanup"); }
    void record(const char* state) { journal_ << state << std::endl; }
};

void run(const Json& request, bool abortable) {
    {
        Recorder recorder(request);
        const auto release = std::filesystem::u8path(text(request, "release"));
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
        const auto stage = abortable ? "Writing" : "Erasing";
        progress(stage);

        // The parent first closes the intended pipe, then releases the loop.
        // Keep stdin open in the stdout-only case to isolate output failure.
        while (!std::filesystem::exists(release)) {
            if (std::chrono::steady_clock::now() >= deadline)
                throw std::runtime_error("Test parent did not release recorder");
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        if (request.at("wait_cancel").get<bool>()) {
            while (!cancelled.load()) {
                progress(stage);
                if (std::chrono::steady_clock::now() >= deadline)
                    throw std::runtime_error("Recorder did not receive cancellation");
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
            }
            recorder.record(abortable ? "abort requested" : "erase continues");
        }

        // Progress must remain safe while an abort or non-abortable erase
        // settles. Returning or throwing at the first failed emit skips this.
        for (int step = 1; step <= 3; ++step) {
            progress(abortable && cancelled.load() ? "Cancelling" : stage, step, 3);
            recorder.record("settling");
        }
        recorder.record("settled");
    }
    if (abortable) check_cancel();
}
} // namespace

Json platform_discover() { return Json::array(); }
Json platform_inspect(const std::string&) { return Json::object(); }
void platform_validate(const Plan&) {}
std::string platform_write(const Json& request, const Plan&) {
    run(request, true);
    return completed_generation([&]() -> std::string {
        if (request.value("generation_failure", false))
            throw std::runtime_error("Injected insertion query failure");
        return "fixture-insertion";
    });
}
void platform_erase(const Json& request) { run(request, false); }
} // namespace oac
