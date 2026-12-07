#include "native.hpp"

#include <chrono>
#include <mutex>

namespace oac::optical {

struct MacOSDrive::State {
    explicit State(std::uint64_t id) : registry_id(id), port(id) {}

    std::uint64_t registry_id;
    CommandPort port;
    mutable std::mutex mutex;
    std::unique_ptr<MountSession> mounts;
    std::vector<std::uint8_t> original_toc;
    std::uint64_t original_media{};
    bool continuous{};
    bool ready{};
    bool closed{};
    std::optional<std::uint64_t> replacement;
    std::optional<std::string> cleanup_failure;

    void record_failure(const std::string& message) {
        if (cleanup_failure) {
            *cleanup_failure += "; " + message;
        } else {
            cleanup_failure = message;
        }
    }

    void confirm() {
        try {
            port.guard();
            require(port.toc() == original_toc, kIOReturnNoMedia,
                "CD layout changed during exclusive access");
        } catch (...) {
            continuous = false;
            throw;
        }
    }

    std::uint64_t wait_for_media() {
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (std::chrono::steady_clock::now() < deadline) {
            require(port.active(), kIOReturnNoDevice, "Optical drive disconnected during release");
            if (const auto media = whole_media(port.service())) {
                return media;
            }
            mounts->drain();
        }
        throw OpticalError(static_cast<std::uint32_t>(kIOReturnTimeout),
            "CD media did not return after releasing exclusive access");
    }

    void finish_mounts() noexcept {
        if (mounts) {
            mounts->finish();
        }
    }

    std::optional<std::uint64_t> finish() {
        if (closed) {
            return replacement;
        }
        ready = false;
        // Commands and close share this object's mutex. A synchronous task has
        // therefore settled before any release or mount restoration can begin.
        const bool owned = port.exclusive();
        if (continuous) {
            try {
                confirm();
                if (!owned) {
                    require(whole_media(port.service()) == original_media, kIOReturnNoMedia,
                        "CD changed before optical ownership was established");
                }
            } catch (const std::exception& error) {
                continuous = false;
                record_failure(error.what());
            }
        }

        const auto released = port.release();
        if (released != kIOReturnSuccess) {
            continuous = false;
            record_failure("The operating system could not release exclusive optical access");
            // All commands have settled. Disposing the MMC/plugin closes its
            // shared user-client connection; clientClose releases ownership.
            // This fallback cannot establish continuity for the returned media.
            port.close();
            finish_mounts();
            closed = true;
            return std::nullopt;
        }

        if (continuous && mounts) {
            try {
                require(mounts->settled(), kIOReturnBusy,
                    "An unfinished disk operation prevents confirming the CD handoff");
                const auto media = owned ? wait_for_media() : original_media;
                confirm();
                require(whole_media(port.service()) == media, kIOReturnNoMedia,
                    "CD changed while restoring the optical device");
                replacement = media;
                try {
                    mounts->restore(port.service());
                } catch (const std::exception& error) {
                    record_failure(error.what());
                }
                require(mounts->settled(), kIOReturnBusy,
                    "Mount restoration is still pending; CD handoff remains unconfirmed");
                // A mount failure is reported separately; it does not undo an
                // independently confirmed insertion or successful audio read.
                confirm();
                require(whole_media(port.service()) == media, kIOReturnNoMedia,
                    "CD changed during mount restoration");
            } catch (const std::exception& error) {
                continuous = false;
                replacement.reset();
                record_failure(error.what());
            }
        }
        finish_mounts();
        port.close();
        closed = true;
        return replacement;
    }
};

MacOSDrive::MacOSDrive(std::uint64_t registry_id) : state_(std::make_unique<State>(registry_id)) {}

MacOSDrive::~MacOSDrive() noexcept {
    try {
        close();
    } catch (...) {
        state_->finish_mounts();
    }
}

void MacOSDrive::acquire(
    std::uint64_t expected_media_id, const std::string& bsd_name, const Cancelled& cancelled) {
    std::lock_guard lock(state_->mutex);
    auto& state = *state_;
    require(!state.closed && !state.ready && !state.mounts, kIOReturnBusy,
        "This optical owner has already been used");
    require(expected_media_id != 0, kIOReturnBadArgument, "Missing expected CD media identity");
    check_cancel(cancelled);

    try {
        require(state.port.active() && whole_media(state.port.service()) == expected_media_id,
            kIOReturnNoMedia, "CD changed before optical ownership was requested");
        state.port.guard();
        state.original_toc = state.port.toc();
        require(whole_media(state.port.service()) == expected_media_id, kIOReturnNoMedia,
            "CD changed while checking its initial layout");
        state.original_media = expected_media_id;
        state.continuous = true;
        state.mounts =
            std::make_unique<MountSession>(state.registry_id, state.port.service(), bsd_name);
        state.mounts->unmount(cancelled);
        check_cancel(cancelled);

        state.confirm();
        require(whole_media(state.port.service()) == expected_media_id, kIOReturnNoMedia,
            "CD changed while unmounting");
        state.port.obtain();
        state.confirm();
        check_cancel(cancelled);
        state.ready = true;
    } catch (...) {
        const auto original_error = std::current_exception();
        try {
            state.finish();
        } catch (const std::exception& error) {
            state.record_failure(error.what());
            state.continuous = false;
            state.finish_mounts();
            state.closed = true;
        }
        std::rethrow_exception(original_error);
    }
}

Reply MacOSDrive::command(
    std::span<const std::uint8_t> cdb, std::size_t capacity, std::uint32_t timeout_ms) {
    std::lock_guard lock(state_->mutex);
    require(state_->ready && !state_->closed, kIOReturnNotOpen,
        "Exclusive optical access is not active");
    if (!state_->port.active()) {
        state_->continuous = false;
    }
    require(state_->continuous, kIOReturnNoMedia, "CD continuity was lost");
    auto result = state_->port.command(cdb, capacity, timeout_ms);
    if (result.media_changed()) {
        state_->continuous = false;
    }
    return result;
}

bool MacOSDrive::media_unchanged() const {
    std::lock_guard lock(state_->mutex);
    return state_->continuous && state_->port.active();
}

std::optional<std::string> MacOSDrive::cleanup_error() const {
    std::lock_guard lock(state_->mutex);
    return state_->cleanup_failure;
}

std::optional<std::uint64_t> MacOSDrive::close() {
    std::lock_guard lock(state_->mutex);
    return state_->finish();
}

}  // namespace oac::optical
