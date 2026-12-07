// Exercise the production ownership state machine with an entirely fake port
// and mount service. No registry discovery or optical command is performed.
#include "native.hpp"

#include <atomic>
#include <condition_variable>
#include <iostream>
#include <mutex>
#include <thread>

namespace oac::optical {
namespace {
struct Environment {
    std::uint64_t media{11};
    bool connected{true};
    bool lock{true};
    bool altered_toc{};
    bool mount_failure{};
    bool pending{};
    bool mounted{true};
    bool change_after_unmount{};
    bool fail_after_takeover{};
    bool release_failure{};
    bool finished{};
    bool disposed{};
    unsigned obtains{};
    unsigned releases{};
    unsigned restores{};
    Reply reply{};
} env;
unsigned checks{};
std::mutex command_mutex;
std::condition_variable command_condition;
bool command_wait{};
bool command_started{};

void check(bool success, const char* message) {
    ++checks;
    if (!success) {
        throw std::runtime_error(message);
    }
}
template <class Function>
void rejects(Function function, const char* message) {
    bool rejected{};
    try {
        function();
    } catch (const OpticalError&) {
        rejected = true;
    }
    check(rejected, message);
}
void reset() {
    env = {};
}
}  // namespace

void require(bool okay, IOReturn code, const std::string& message) {
    if (!okay) {
        throw OpticalError(static_cast<std::uint32_t>(code), message);
    }
}
void check_cancel(const Cancelled& check) {
    require(!check || !check(), kIOReturnAborted, "Cancelled");
}
std::uint64_t whole_media(io_service_t) {
    return env.media;
}
bool Reply::media_changed() const {
    return task_status == 5;
}
CommandPort::CommandPort(std::uint64_t id) : registry_id_(id) {}
CommandPort::~CommandPort() noexcept = default;
void CommandPort::close() noexcept {
    env.disposed = true;
    exclusive_ = false;
}
bool CommandPort::active() const {
    return env.connected;
}
void CommandPort::guard() {
    require(env.connected && env.lock, kIOReturnNoMedia, "Disconnected or unlocked");
}
std::vector<std::uint8_t> CommandPort::toc() {
    return {static_cast<std::uint8_t>(env.altered_toc)};
}
void CommandPort::obtain() {
    ++env.obtains;
    exclusive_ = true;
    env.media = 0;
    if (env.fail_after_takeover) {
        env.lock = false;
    }
}
IOReturn CommandPort::release() noexcept {
    if (!exclusive_) {
        return kIOReturnSuccess;
    }
    ++env.releases;
    if (env.release_failure) {
        return kIOReturnBusy;
    }
    exclusive_ = false;
    env.media = 12;
    return kIOReturnSuccess;
}
Reply CommandPort::command(std::span<const std::uint8_t>, std::size_t, std::uint32_t) {
    std::unique_lock lock(command_mutex);
    command_started = true;
    command_condition.notify_all();
    command_condition.wait(lock, [] { return !command_wait; });
    return env.reply;
}
struct MountSession::State {};
MountSession::MountSession(std::uint64_t, io_service_t, const std::string&)
    : state_(std::make_shared<State>()) {}
MountSession::~MountSession() noexcept = default;
void MountSession::unmount(const Cancelled& cancelled) {
    env.mounted = false;
    if (env.change_after_unmount) {
        env.media = 99;
    }
    check_cancel(cancelled);
}
void MountSession::restore(io_service_t) {
    ++env.restores;
    require(!env.mount_failure, kIOReturnError, "Mount restoration failed");
    env.mounted = true;
}
void MountSession::drain() {}
bool MountSession::settled() const {
    return !env.pending;
}
void MountSession::finish() noexcept {
    env.finished = true;
}

void success() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    check(drive.media_unchanged() && env.media == 0,
        "Missing kernel media during ownership is expected");
    check(drive.close() == 12, "Verified release must bridge the replacement media ID");
    check(env.mounted && env.restores == 1 && env.releases == 1,
        "Release must restore original mounts once");
    check(drive.close() == 12 && env.releases == 1, "Successful close must be idempotent");
}
void cancellation() {
    reset();
    MacOSDrive drive(1);
    rejects([&] { drive.acquire(11, "disk9", [] { return !env.mounted; }); },
        "Unmount cancellation must propagate");
    check(env.mounted && env.restores == 1 && env.obtains == 0,
        "Cancellation must restore completed unmount");
}
void failed_handoff() {
    reset();
    env.change_after_unmount = true;
    MacOSDrive drive(1);
    rejects([&] { drive.acquire(11, "disk9", {}); }, "Changed generation must abort takeover");
    check(!drive.media_unchanged() && !drive.close() && env.obtains == 0,
        "Changed media cannot be bridged");
}
void failed_post_guard() {
    reset();
    env.fail_after_takeover = true;
    MacOSDrive drive(1);
    rejects([&] { drive.acquire(11, "disk9", {}); }, "Lost lock must reject acquired media");
    check(env.releases == 1 && !drive.close() && env.restores == 0,
        "Failed post-guard must still release without bridging");
}
void command_change() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    env.reply.task_status = 5;
    const std::array<std::uint8_t, 6> cdb{};
    drive.command(cdb, 0, 1000);
    check(!drive.media_unchanged(), "Observed reset must invalidate continuity immediately");
    rejects(
        [&] { drive.command(cdb, 0, 1000); }, "Later commands must not erase the observed reset");
    check(!drive.close() && env.releases == 1 && env.restores == 0,
        "Reset cleanup must release without linking media");
}
void disconnected() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    env.connected = false;
    check(!drive.media_unchanged(),
        "Physical-service disappearance must be visible without another read");
    check(!drive.close(), "A disconnected device must not return a replacement media ID");
}
void cleanup_failure() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    env.mount_failure = true;
    check(drive.close() == 12,
        "A mount-only failure must preserve independently verified insertion continuity");
    check(drive.cleanup_error().has_value(), "Mount failure must be available separately");
}
void release_failure() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    env.release_failure = true;
    check(!drive.close() && env.finished && env.disposed,
        "Failed release must dispose the complete user client after commands settle");
    check(!drive.close() && env.releases == 1 && drive.cleanup_error().has_value(),
        "Failed release must remain reported without a Python cleanup retry");
}
void unfinished_unmount() {
    reset();
    MacOSDrive drive(1);
    env.pending = true;
    rejects([&] { drive.acquire(11, "disk9", [] { return !env.mounted; }); },
        "Cancelled pending acquisition must fail");
    check(!drive.close() && env.restores == 0 && drive.cleanup_error().has_value(),
        "Pending DA operation must prevent restoration and bridging");
}
void settling_command() {
    reset();
    MacOSDrive drive(1);
    drive.acquire(11, "disk9", {});
    command_wait = true;
    command_started = false;
    std::atomic<bool> closed{};
    std::thread reader([&] {
        const std::array<std::uint8_t, 6> cdb{};
        drive.command(cdb, 0, 1000);
    });
    {
        std::unique_lock lock(command_mutex);
        command_condition.wait(lock, [] { return command_started; });
    }
    std::thread cleanup([&] {
        drive.close();
        closed = true;
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    check(!closed.load() && env.releases == 0,
        "Cleanup must wait until an active synchronous task settles");
    {
        std::lock_guard lock(command_mutex);
        command_wait = false;
    }
    command_condition.notify_all();
    reader.join();
    cleanup.join();
    check(closed && env.releases == 1, "Settled command must permit cleanup");
}
}  // namespace oac::optical

int main() {
    using namespace oac::optical;
    try {
        success();
        cancellation();
        failed_handoff();
        failed_post_guard();
        command_change();
        disconnected();
        cleanup_failure();
        release_failure();
        unfinished_unmount();
        settling_command();
        std::cout << checks << " offline ownership checks passed\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
