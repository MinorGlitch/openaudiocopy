#include "native.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <dispatch/dispatch.h>
#include <mutex>
#include <thread>

namespace oac::optical {
namespace {

struct Volume {
    VolumeKey key;
    CFHandle<DADiskRef> disk;
    CFHandle<CFURLRef> mount_path;
};

std::vector<Volume> volumes(DASessionRef session, io_service_t service) {
    std::uint64_t registry_id{};
    require(IORegistryEntryGetRegistryEntryID(service, &registry_id) == kIOReturnSuccess,
        kIOReturnNoDevice, "Optical drive disconnected");
    io_iterator_t iterator{};
    const auto status = IORegistryEntryCreateIterator(
        service, kIOServicePlane, kIORegistryIterateRecursively, &iterator);
    require(status == kIOReturnSuccess, status, "Cannot enumerate optical volumes");
    IOHandle owned(iterator);
    std::vector<Volume> result;
    while (const auto media = IOIteratorNext(iterator)) {
        IOHandle child(media);
        if (!IOObjectConformsTo(media, "IOMedia")) {
            continue;
        }
        CFHandle<DADiskRef> disk(DADiskCreateFromIOMedia(nullptr, session, media));
        if (!disk) {
            continue;
        }
        CFHandle<CFDictionaryRef> description(DADiskCopyDescription(disk.get()));
        if (!description) {
            continue;
        }
        const auto path = static_cast<CFURLRef>(
            CFDictionaryGetValue(description.get(), kDADiskDescriptionVolumePathKey));
        CFHandle<CFURLRef> mounted(path && CFGetTypeID(path) == CFURLGetTypeID()
                                       ? static_cast<CFURLRef>(CFRetain(path))
                                       : nullptr);
        result.push_back({volume_key(media, registry_id), std::move(disk), std::move(mounted)});
    }
    return result;
}

DADissenterRef busy() noexcept {
    return DADissenterCreate(
        nullptr, kDAReturnBusy, CFSTR("OpenAudioCopy is using this optical drive"));
}

}  // namespace

struct MountSession::State {
    struct MountedVolume {
        VolumeKey key;
        CFHandle<CFURLRef> path;
    };
    enum class Kind { Claim, Unmount, Mount };
    struct Operation {
        explicit Operation(Kind value) : kind(value) {}
        Kind kind;
        std::mutex mutex;
        std::condition_variable condition;
        bool done{};
        DAReturn status{kDAReturnError};
        CFHandle<CFStringRef> detail;
    };
    struct Completion {
        std::shared_ptr<State> owner;
        std::shared_ptr<Operation> operation;
        Kind kind;
    };

    explicit State(std::uint64_t id)
        : registry_id(id),
          queue(dispatch_queue_create("org.openaudiocopy.optical.mounts", DISPATCH_QUEUE_SERIAL)),
          session(DASessionCreate(nullptr)) {
        if (!queue || !session) {
            if (queue) {
                dispatch_release(queue);
            }
            queue = nullptr;
            require(false, kIOReturnNoResources, "Cannot create disk arbitration session");
        }
        DASessionSetDispatchQueue(session.get(), queue);
    }
    ~State() noexcept {
        if (session) {
            DASessionSetDispatchQueue(session.get(), nullptr);
        }
        if (queue) {
            dispatch_release(queue);
        }
    }

    std::uint64_t registry_id;
    dispatch_queue_t queue;
    CFHandle<DASessionRef> session;
    CFHandle<DADiskRef> disk;
    std::vector<MountedVolume> mounted;
    std::optional<VolumeKey> allowed_mount;
    bool claimed{};
    bool unmounted{};
    bool pending{};
    bool finished{};

    void sync(const std::function<void()>& function) const {
        struct Call {
            const std::function<void()>& function;
            std::exception_ptr error;
        } call{function, {}};
        dispatch_sync_f(queue, &call, [](void* context) {
            auto& work = *static_cast<Call*>(context);
            try {
                work.function();
            } catch (...) {
                work.error = std::current_exception();
            }
        });
        if (call.error) {
            std::rethrow_exception(call.error);
        }
    }

    bool matches(DADiskRef value) const {
        IOHandle media(DADiskCopyIOMedia(value));
        return media.get() && belongs_to(media.get(), registry_id);
    }

    static DADissenterRef refuse_release(DADiskRef, void*) noexcept { return busy(); }
    static DADissenterRef mount_approval(DADiskRef disk, void* context) noexcept {
        auto& self = *static_cast<State*>(context);
        if (self.finished || !self.matches(disk)) {
            return nullptr;
        }
        try {
            IOHandle media(DADiskCopyIOMedia(disk));
            if (self.allowed_mount && media.get() &&
                volume_key(media.get(), self.registry_id) == *self.allowed_mount) {
                return nullptr;
            }
        } catch (...) {
            // A volume that cannot be identified is refused like any other.
            return busy();
        }
        return busy();
    }
    static DADissenterRef eject_approval(DADiskRef disk, void* context) noexcept {
        const auto& self = *static_cast<State*>(context);
        return !self.finished && self.matches(disk) ? busy() : nullptr;
    }

    static void complete(DADiskRef, DADissenterRef dissenter, void* context) noexcept {
        // The OS owns this completion context until calling us. Even after a
        // timeout it retains the DA session, queue and state; no raw owner can
        // be freed underneath a late callback.
        std::unique_ptr<Completion> completion(static_cast<Completion*>(context));
        auto& self = *completion->owner;
        const auto status = dissenter ? DADissenterGetStatus(dissenter) : kDAReturnSuccess;
        if (status == kDAReturnSuccess) {
            if (completion->kind == Kind::Claim) {
                self.claimed = true;
            }
            if (completion->kind == Kind::Unmount) {
                self.unmounted = true;
            }
        }
        self.pending = false;
        if (self.finished) {
            if (self.claimed) {
                DADiskUnclaim(self.disk.get());
                self.claimed = false;
            }
            DASessionSetDispatchQueue(self.session.get(), nullptr);
        }
        {
            std::lock_guard lock(completion->operation->mutex);
            completion->operation->status = status;
            if (dissenter) {
                const auto detail = DADissenterGetStatusString(dissenter);
                if (detail) {
                    completion->operation->detail =
                        CFHandle<CFStringRef>(static_cast<CFStringRef>(CFRetain(detail)));
                }
            }
            completion->operation->done = true;
        }
        completion->operation->condition.notify_all();
    }

    static void wait(const std::shared_ptr<Operation>& operation, const Cancelled& cancelled) {
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(30);
        bool stop_requested = false;
        std::exception_ptr callback_error;
        std::unique_lock lock(operation->mutex);
        while (!operation->done) {
            lock.unlock();
            if (!stop_requested && cancelled) {
                try {
                    stop_requested = cancelled();
                } catch (...) {
                    callback_error = std::current_exception();
                    stop_requested = true;
                }
            }
            lock.lock();
            require(std::chrono::steady_clock::now() < deadline, kIOReturnTimeout,
                "Disk arbitration did not settle; mount state is unconfirmed");
            operation->condition.wait_for(
                lock, std::chrono::milliseconds(50), [&] { return operation->done; });
        }
        const auto status = operation->status;
        lock.unlock();
        if (status != kDAReturnSuccess) {
            const auto name = operation->kind == Kind::Claim     ? "claim"
                              : operation->kind == Kind::Unmount ? "unmount"
                                                                 : "mount restoration";
            std::array<char, 16> code{};
            std::snprintf(code.data(), code.size(), "0x%08x", static_cast<unsigned>(status));
            std::string message =
                std::string("Disk arbitration ") + name + " failed (" + code.data() + ")";
            std::array<char, 512> detail{};
            if (operation->detail &&
                CFStringGetCString(operation->detail.get(), detail.data(),
                    static_cast<CFIndex>(detail.size()), kCFStringEncodingUTF8)) {
                message += std::string(": ") + detail.data();
            }
            throw OpticalError(static_cast<std::uint32_t>(status), message);
        }
        if (callback_error) {
            std::rethrow_exception(callback_error);
        }
        require(!stop_requested, kIOReturnAborted, "Optical operation cancelled");
    }

    void stop() noexcept {
        if (finished) {
            return;
        }
        finished = true;
        DAUnregisterCallback(session.get(), reinterpret_cast<void*>(mount_approval), this);
        DAUnregisterCallback(session.get(), reinterpret_cast<void*>(eject_approval), this);
        if (claimed) {
            DADiskUnclaim(disk.get());
            claimed = false;
        }
        // Keep processing a pending completion. Its shared context owns us and
        // releases any late claim, then detaches this dispatch queue itself.
        if (!pending) {
            DASessionSetDispatchQueue(session.get(), nullptr);
        }
    }
};

MountSession::MountSession(
    std::uint64_t registry_id, io_service_t service, const std::string& bsd_name)
    : state_(std::make_shared<State>(registry_id)) {
    try {
        state_->sync([&] {
            require(bsd_name.starts_with("disk") && bsd_name.size() > 4 &&
                        std::all_of(bsd_name.begin() + 4, bsd_name.end(),
                            [](unsigned char ch) { return std::isdigit(ch); }),
                kIOReturnBadArgument, "Invalid whole-disc BSD name");
            state_->disk = CFHandle<DADiskRef>(
                DADiskCreateFromBSDName(nullptr, state_->session.get(), bsd_name.c_str()));
            require(state_->disk && state_->matches(state_->disk.get()), kIOReturnNoMedia,
                "BSD device no longer belongs to this CD drive");
            for (auto& volume : volumes(state_->session.get(), service)) {
                if (volume.mount_path) {
                    state_->mounted.push_back(
                        {std::move(volume.key), std::move(volume.mount_path)});
                }
            }
            DARegisterDiskMountApprovalCallback(
                state_->session.get(), nullptr, State::mount_approval, state_.get());
            DARegisterDiskEjectApprovalCallback(
                state_->session.get(), nullptr, State::eject_approval, state_.get());
        });
    } catch (...) {
        finish();
        throw;
    }
}

MountSession::~MountSession() noexcept {
    finish();
}

void MountSession::unmount(const Cancelled& cancelled) {
    for (const auto kind : {State::Kind::Claim, State::Kind::Unmount}) {
        if (kind == State::Kind::Unmount && state_->mounted.empty()) {
            continue;
        }
        check_cancel(cancelled);
        const auto operation = std::make_shared<State::Operation>(kind);
        state_->sync([&] {
            require(!state_->pending && !state_->finished, kIOReturnBusy,
                "A disk arbitration operation is still pending");
            auto* context = new State::Completion{state_, operation, kind};
            state_->pending = true;
            if (kind == State::Kind::Claim) {
                DADiskClaim(state_->disk.get(), kDADiskClaimOptionDefault, State::refuse_release,
                    state_.get(), State::complete, context);
            } else {
                DADiskUnmount(
                    state_->disk.get(), kDADiskUnmountOptionWhole, State::complete, context);
            }
        });
        State::wait(operation, cancelled);
    }
}

void MountSession::restore(io_service_t service) {
    std::vector<Volume> current;
    state_->sync([&] {
        require(!state_->pending, kIOReturnBusy,
            "Unfinished disk operation prevents safe mount restoration");
        if (state_->unmounted) {
            current = volumes(state_->session.get(), service);
        }
    });
    // The saved mounted list is immutable after construction. Changes to DA
    // callback state remain on its serial queue while each operation settles.
    for (const auto& previous : state_->mounted) {
        const auto operation = std::make_shared<State::Operation>(State::Kind::Mount);
        bool submitted = false;
        state_->sync([&] {
            if (!state_->unmounted) {
                return;
            }
            auto found = current.end();
            for (auto it = current.begin(); it != current.end(); ++it) {
                if (it->key != previous.key) {
                    continue;
                }
                require(found == current.end(), kIOReturnError,
                    "Restored optical volume identity is ambiguous");
                found = it;
            }
            require(found != current.end(), kIOReturnNoMedia,
                "Previously mounted optical volume did not return");
            if (found->mount_path) {
                return;
            }
            const auto path = restore_mount_path(previous.path.get());
            state_->allowed_mount = previous.key;
            auto* context = new State::Completion{state_, operation, State::Kind::Mount};
            state_->pending = true;
            submitted = true;
            DADiskMount(
                found->disk.get(), path, kDADiskMountOptionDefault, State::complete, context);
        });
        if (submitted) {
            try {
                State::wait(operation, {});
            } catch (...) {
                state_->sync([&] { state_->allowed_mount.reset(); });
                throw;
            }
            state_->sync([&] { state_->allowed_mount.reset(); });
        }
    }
    state_->sync([&] { state_->unmounted = false; });
}

void MountSession::drain() {
    // DA callbacks continue on their own queue during native SCSI commands.
    // This wait only paces registry polling while the kernel republishes media.
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
}

bool MountSession::settled() const {
    bool done{};
    state_->sync([&] { done = !state_->pending; });
    return done;
}

void MountSession::finish() noexcept {
    try {
        state_->sync([&] { state_->stop(); });
    } catch (...) {  // NOLINT(bugprone-empty-catch)
        // This runs from destructors and error paths, which cannot report it.
    }
}

}  // namespace oac::optical
