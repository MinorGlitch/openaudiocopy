// macOS recorders: DiscRecording writes a first session at once and erases;
// OpenAudioCopy's own raw writer takes what DiscRecording cannot write
// exactly: a later session, other track numbers, tracks under four seconds
// and audio before sector zero.
#include "macos_cf.hpp"
#include "macos_scsi.hpp"
#include "raw_writer.hpp"
#include "writer.hpp"
#include <DiscRecording/DiscRecording.h>
#include <IOKit/IOKitLib.h>
#include <algorithm>
#include <chrono>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <unordered_map>
#include <vector>

namespace oac {
namespace {
class IOObject {
public:
    io_object_t value;
    explicit IOObject(io_object_t object) : value(object) {}
    ~IOObject() {
        if (value) {
            IOObjectRelease(value);
        }
    }
    IOObject(const IOObject&) = delete;
};

std::uint64_t registry_id(io_registry_entry_t entry) {
    std::uint64_t value = 0;
    if (IORegistryEntryGetRegistryEntryID(entry, &value) != KERN_SUCCESS || !value) {
        throw std::runtime_error("Cannot identify the optical device");
    }
    return value;
}

std::string device_id(DRDeviceRef device) {
    CF<CFDictionaryRef> info(DRDeviceCopyInfo(device));
    auto path = utf8(get(info, kDRDeviceIORegistryEntryPathKey));
    IOObject entry(IORegistryEntryFromPath(kIOMainPortDefault, path.c_str()));
    if (!entry.value) {
        throw std::runtime_error("Optical device disconnected");
    }
    // DiscRecording exposes the same Type05 drive entry used by our reader.
    return "macos:" + std::to_string(registry_id(entry.value));
}

std::uint64_t registry(const std::string& identifier) {
    if (identifier.rfind("macos:", 0) != 0) {
        throw std::runtime_error("Invalid recorder identity");
    }
    auto decimal = identifier.substr(6);
    if (decimal.empty() || decimal.find_first_not_of("0123456789") != std::string::npos) {
        throw std::runtime_error("Invalid recorder identity");
    }
    return std::stoull(decimal);
}

CF<DRDeviceRef> open_device(const std::string& identifier) {
    IOObject entry(IOServiceGetMatchingService(
        kIOMainPortDefault, IORegistryEntryIDMatching(registry(identifier))));
    if (!entry.value) {
        throw std::runtime_error("Optical device disconnected");
    }
    io_string_t path;
    if (IORegistryEntryGetPath(entry.value, kIOServicePlane, path) != KERN_SUCCESS) {
        throw std::runtime_error("Cannot locate the optical device");
    }
    return CF<DRDeviceRef>(DRDeviceCopyDeviceForIORegistryEntryPath(string(path)));
}

std::string media_generation(DRDeviceRef device) {
    CF<CFDictionaryRef> info(DRDeviceCopyInfo(device));
    auto path = utf8(get(info, kDRDeviceIORegistryEntryPathKey));
    IOObject root(IORegistryEntryFromPath(kIOMainPortDefault, path.c_str()));
    io_iterator_t iterator = 0;
    if (!root.value || IORegistryEntryCreateIterator(root.value, kIOServicePlane,
                           kIORegistryIterateRecursively, &iterator) != KERN_SUCCESS) {
        throw std::runtime_error("Cannot identify the inserted disc");
    }
    IOObject children(iterator);
    std::string generation;
    while (auto child = IOIteratorNext(iterator)) {
        IOObject item(child);
        if (IOObjectConformsTo(child, "IOCDMedia")) {
            if (!generation.empty()) {
                throw std::runtime_error("Ambiguous inserted disc");
            }
            generation = std::to_string(registry_id(child));
        }
    }
    if (generation.empty()) {
        throw std::runtime_error("Insert a CD");
    }
    return generation;
}

Json recorder(DRDeviceRef device) {
    CF<CFDictionaryRef> info(DRDeviceCopyInfo(device));
    return {
        {"identifier", device_id(device)}, {"name", utf8(get(info, kDRDeviceVendorNameKey)) + " " +
                                                        utf8(get(info, kDRDeviceProductNameKey))}};
}

// The drive's raw-writing features and the disc's sessions, read through the
// MMC interface. Null when another program holds the drive.
struct MmcFacts {
    std::optional<mmc::Mastering> mastering;
    Json details;
};

MmcFacts mmc_facts(std::uint64_t registry_id) {
    MmcFacts facts;
    try {
        MacTransport transport(registry_id);
        mmc::Drive drive(transport);
        facts.mastering = drive.mastering();
        facts.details = mmc::disc_details(drive.disc_information());
        if (auto atip = drive.atip()) {
            facts.details["atip_lead_in"] = mmc::msf_text(atip->lead_in);
        }
    } catch (const std::exception&) {  // NOLINT(bugprone-empty-catch)
        // These facts are optional: keep whatever was read before another
        // program took the drive or the disc stopped answering.
    }
    return facts;
}

Json inspect(DRDeviceRef device, std::uint64_t registry_id) {
    CF<CFDictionaryRef> info(DRDeviceCopyInfo(device));
    CF<CFDictionaryRef> status(DRDeviceCopyStatus(device));
    auto media = dictionary(get(status, kDRDeviceMediaInfoKey));
    auto caps = dictionary(get(info, kDRDeviceWriteCapabilitiesKey));
    auto type = get(media, kDRDeviceMediaTypeKey);
    std::string kind = "Other";
    if (type && CFEqual(type, kDRDeviceMediaTypeCDROM)) {
        kind = "CD-ROM";
    } else if (type && CFEqual(type, kDRDeviceMediaTypeCDR)) {
        kind = "CD-R";
    } else if (type && CFEqual(type, kDRDeviceMediaTypeCDRW)) {
        kind = "CD-RW";
    }
    Json speeds = Json::array();
    auto speed_list = get(status, kDRDeviceBurnSpeedsKey);
    if (speed_list && CFGetTypeID(speed_list) == CFArrayGetTypeID()) {
        auto array = static_cast<CFArrayRef>(speed_list);
        for (CFIndex i = 0; i < CFArrayGetCount(array); ++i) {
            auto value = static_cast<int>(numeric(CFArrayGetValueAtIndex(array, i)));
            if (value > 0) {
                speeds.push_back(value);
            }
        }
    }
    // DiscRecording reports free and used blocks; together they are the
    // disc's capacity, as the other platforms report it.
    auto free = static_cast<std::int64_t>(numeric(get(media, kDRDeviceMediaBlocksFreeKey)));
    auto used = static_cast<std::int64_t>(numeric(get(media, kDRDeviceMediaBlocksUsedKey)));
    bool blank = yes(media, kDRDeviceMediaIsBlankKey);
    // The disc's state, beside the drive's status dictionary above.
    Json disc_status = blank                                       ? Json("empty")
                       : yes(media, kDRDeviceMediaIsAppendableKey) ? Json("open")
                                                                   : Json("finished");
    bool session_at_once = yes(caps, kDRDeviceCanWriteCDSAOKey);
    Json capabilities = {{"cd_text", yes(caps, kDRDeviceCanWriteCDTextKey)},
        {"codes", yes(caps, kDRDeviceCanWriteISRCKey)},
        {"indices", yes(caps, kDRDeviceCanWriteIndexPointsKey)},
        {"recorded_pregaps", session_at_once}, {"negative_prefix", false},
        {"simulation", yes(caps, kDRDeviceCanTestWriteCDKey)}, {"capacity_test", false},
        {"overburn", false}, {"short_tracks", nullptr},
        // DiscRecording can keep a session-at-once disc open, but has no first
        // track number and appends only data sessions.
        {"leave_open", session_at_once}, {"first_track_number", false}, {"append_session", false}};
    Json details = {{"status", disc_status}, {"used", used}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}, {"sessions", 0}, {"last_track", 0}, {"next_lead_in", nullptr}};

    auto facts = mmc_facts(registry_id);
    if (facts.mastering) {
        capabilities = with_raw(capabilities, *facts.mastering);
        capabilities = with_raw_capacity(capabilities, *facts.mastering);
    }
    if (facts.details.is_object()) {
        facts.details["used"] = used;
        details = facts.details;
    }
    return {{"recorder", recorder(device)}, {"generation", media_generation(device)},
        {"kind", kind}, {"blank", blank}, {"erasable", yes(media, kDRDeviceMediaIsErasableKey)},
        {"capacity", free + used}, {"speeds", speeds}, {"capabilities", capabilities},
        {"details", details}};
}

struct Exclusive {
    DRDeviceRef device;
    explicit Exclusive(DRDeviceRef value) : device(value) {
        status_check(DRDeviceAcquireExclusiveAccess(device), "Exclusive recorder access");
    }
    ~Exclusive() { DRDeviceReleaseExclusiveAccess(device); }
};

struct Audio {
    PcmFile source;
    Track track;
    std::mutex mutex;
    std::string error;
    Audio(const Plan& plan, const Track& value) : source(plan), track(value) {}
};
std::unordered_map<DRTrackRef, std::unique_ptr<Audio>> audio;

OSStatus produce(DRTrackRef track, DRTrackMessage message, void* parameter) {
    auto found = audio.find(track);
    if (found == audio.end()) {
        return static_cast<OSStatus>(kDRFunctionNotSupportedErr);
    }
    auto& data = *found->second;
    std::lock_guard<std::mutex> guard(data.mutex);
    try {
        if (message == kDRTrackMessagePreBurn || message == kDRTrackMessagePostBurn) {
            return noErr;
        }
        if (message == kDRTrackMessageEstimateLength) {
            *static_cast<UInt64*>(parameter) =
                static_cast<UInt64>(data.track.end - data.track.index_one);
            return noErr;
        }
        if (message != kDRTrackMessageProduceData && message != kDRTrackMessageProducePreGap) {
            return static_cast<OSStatus>(kDRFunctionNotSupportedErr);
        }
        auto& output = *static_cast<DRTrackProductionInfo*>(parameter);
        output.actCount = 0;
        const bool pregap = message == kDRTrackMessageProducePreGap;
        auto start = pregap ? data.track.start : data.track.index_one;
        auto end = pregap ? data.track.index_one : data.track.end;
        auto length = static_cast<std::uint64_t>((end - start) * 2352);
        if (output.blockSize != 2352 || output.requestedAddress > length ||
            output.requestedAddress % 2352) {
            throw std::runtime_error("Unexpected audio request from DiscRecording");
        }
        // reqCount is buffer capacity, not a sector-aligned transfer length.
        // DiscRecording's own production test supplies 131072-byte buffers.
        const auto capacity = output.reqCount - output.reqCount % 2352;
        if (output.requestedAddress < length && (!capacity || !output.buffer)) {
            throw std::runtime_error("DiscRecording supplied no room for an audio sector");
        }
        auto count = static_cast<UInt32>(
            std::min<std::uint64_t>(capacity, length - output.requestedAddress));
        if (count) {
            data.source.read((start + session_pregap) * sector_bytes +
                                 static_cast<std::int64_t>(output.requestedAddress),
                static_cast<char*>(output.buffer), count);
        }
        output.actCount = count;
        if (output.requestedAddress + count == length) {
            output.flags |= kDRFlagNoMoreData;
        }
        return noErr;
    } catch (const std::exception& error) {
        data.error = error.what();
        return static_cast<OSStatus>(kDRInternalErr);
    }
}

void add_text(DRCDTextBlockRef block, CFIndex track, CFStringRef key, const std::string& value) {
    auto original = string(value);
    DRCDTextBlockSetValue(block, track, key, original);
    auto saved = DRCDTextBlockGetValue(block, track, key);
    if (!saved || !CFEqual(original, saved)) {
        throw std::runtime_error("CD-Text contains characters outside ISO-8859-1");
    }
}

CF<DRCDTextBlockRef> cd_text(const Plan& plan) {
    CF<DRCDTextBlockRef> block(DRCDTextBlockCreate(CFSTR(""), kCFStringEncodingISOLatin1));
    add_text(block, 0, kDRCDTextTitleKey, plan.title);
    add_text(block, 0, kDRCDTextPerformerKey, plan.performer);
    add_text(block, 0, kDRCDTextComposerKey, plan.composer);
    add_text(block, 0, kDRCDTextMCNISRCKey, plan.catalog);
    for (const auto& track : plan.tracks) {
        add_text(block, track.number, kDRCDTextTitleKey, track.title);
        add_text(block, track.number, kDRCDTextPerformerKey, track.performer);
        add_text(block, track.number, kDRCDTextComposerKey, track.composer);
        add_text(block, track.number, kDRCDTextMCNISRCKey, track.isrc);
    }
    if (DRCDTextBlockFlatten(block)) {
        throw std::runtime_error("The project's CD-Text is too large for a CD");
    }
    return block;
}

std::string failure(CFDictionaryRef status) {
    CF<CFStringRef> description(CFCopyDescription(status));
    return "DiscRecording failed: " + utf8(description);
}

// The tracks come in disc order, so a failure names the first track that
// could not be produced.
void wait_burn(DRBurnRef burn, const std::vector<DRTrackRef>& tracks) {
    bool abort_sent = false;
    for (;;) {
        CF<CFDictionaryRef> status(DRBurnCopyStatus(burn));
        auto state = get(status, kDRStatusStateKey);
        if (state && CFEqual(state, kDRStatusStateDone)) {
            return;
        }
        if (state && CFEqual(state, kDRStatusStateFailed)) {
            if (abort_sent) {
                throw Cancelled();
            }
            for (auto track : tracks) {
                auto& data = *audio.at(track);
                std::lock_guard<std::mutex> guard(data.mutex);
                if (!data.error.empty()) {
                    throw std::runtime_error(data.error);
                }
            }
            throw std::runtime_error(failure(status));
        }
        if (cancelled.load() && !abort_sent) {
            DRBurnAbort(burn);
            abort_sent = true;
        }
        auto stage = abort_sent                                          ? "Cancelling"
                     : state && CFEqual(state, kDRStatusStateTrackWrite) ? "Writing"
                                                                         : "Finishing disc";
        progress(stage, static_cast<int>(numeric(get(status, kDRStatusPercentCompleteKey)) * 10000),
            10000, static_cast<int>(numeric(get(status, kDRStatusCurrentTrackKey))));
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
}
}  // namespace

Json platform_discover() {
    CF<CFArrayRef> devices(DRCopyDeviceArray());
    Json result = Json::array();
    for (CFIndex i = 0; i < CFArrayGetCount(devices); ++i) {
        auto device =
            static_cast<DRDeviceRef>(const_cast<void*>(CFArrayGetValueAtIndex(devices, i)));
        CF<CFDictionaryRef> info(DRDeviceCopyInfo(device));
        if (yes(dictionary(get(info, kDRDeviceWriteCapabilitiesKey)), kDRDeviceCanWriteCDSAOKey)) {
            result.push_back(recorder(device));
        }
    }
    return result;
}

Json platform_inspect(const std::string& identifier) {
    auto device = open_device(identifier);
    return inspect(device, registry(identifier));
}

void platform_validate(const Plan& plan) {
    if (plan.has_text()) {
        cd_text(plan);
    }
}

namespace {
void require_generation(DRDeviceRef device, const Json& request) {
    if (media_generation(device) != request.at("generation").get<std::string>()) {
        throw std::runtime_error("The disc was removed or replaced; inspect it again");
    }
}

void write_session_at_once(DRDeviceRef device, const Json& request, const Plan& plan) {
    Exclusive ownership(device);
    require_generation(device, request);
    CF<DRBurnRef> burn(DRBurnCreate(device));
    auto props = properties();
    CFDictionarySetValue(props, kDRBurnStrategyKey, kDRBurnStrategyCDSAO);
    CFDictionarySetValue(props, kDRBurnStrategyIsRequiredKey, kCFBooleanTrue);
    CFDictionarySetValue(props, kDRBurnAppendableKey,
        request.at("leave_open").get<bool>() ? kCFBooleanTrue : kCFBooleanFalse);
    CFDictionarySetValue(props, kDRBurnOverwriteDiscKey, kCFBooleanFalse);
    CFDictionarySetValue(props, kDRBurnVerifyDiscKey, kCFBooleanFalse);
    CFDictionarySetValue(props, kDRSynchronousBehaviorKey, kCFBooleanFalse);
    CFDictionarySetValue(props, kDRBurnCompletionActionKey, kDRBurnCompletionActionMount);
    CFDictionarySetValue(props, kDRBurnFailureActionKey, kDRBurnFailureActionNone);
    CFDictionarySetValue(props, kDRBurnTestingKey,
        request.at("simulate").get<bool>() ? kCFBooleanTrue : kCFBooleanFalse);
    CFDictionarySetValue(props, kDRBurnUnderrunProtectionKey, kCFBooleanTrue);
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    if (speed) {
        set_number(props, kDRBurnRequestedSpeedKey, speed);
    }
    set_data(props, kDRMediaCatalogNumberKey, plan.catalog);
    if (plan.has_text()) {
        auto block = cd_text(plan);
        const void* item = block.get();
        CF<CFArrayRef> blocks(CFArrayCreate(nullptr, &item, 1, &kCFTypeArrayCallBacks));
        CFDictionarySetValue(props, kDRCDTextKey, blocks);
    }
    DRBurnSetProperties(burn, props);

    CF<CFMutableArrayRef> tracks(CFArrayCreateMutable(nullptr, 0, &kCFTypeArrayCallBacks));
    std::vector<DRTrackRef> order;
    struct Clear {
        ~Clear() { audio.clear(); }
    } clear;
    for (const auto& track : plan.tracks) {
        auto p = properties();
        set_number(p, kDRTrackLengthKey, track.end - track.index_one);
        set_number(p, kDRBlockSizeKey, kDRBlockSizeAudio);
        set_number(p, kDRBlockTypeKey, kDRBlockTypeAudio);
        set_number(p, kDRDataFormKey, kDRDataFormAudio);
        set_number(p, kDRSessionFormatKey, kDRSessionFormatAudio);
        set_number(p, kDRTrackModeKey, kDRTrackModeAudio);
        set_number(p, kDRPreGapLengthKey, track.index_one - track.start);
        CFDictionarySetValue(p, kDRPreGapIsRequiredKey, kCFBooleanTrue);
        CFDictionarySetValue(
            p, kDRAudioPreEmphasisKey, track.emphasis ? kCFBooleanTrue : kCFBooleanFalse);
        CFDictionarySetValue(p, kDRAudioFourChannelKey, kCFBooleanFalse);
        CFDictionarySetValue(p, kDRSerialCopyManagementStateKey,
            track.copy ? kDRSCMSCopyrightFree : kDRSCMSCopyrightProtectedCopy);
        CFDictionarySetValue(p, kDRVerificationTypeKey, kDRVerificationTypeNone);
        set_data(p, kDRTrackISRCKey, track.isrc);
        CF<CFMutableArrayRef> indices(CFArrayCreateMutable(nullptr, 0, &kCFTypeArrayCallBacks));
        for (auto position : track.indices) {
            auto value = number(position - track.index_one);
            CFArrayAppendValue(indices, value);
        }
        if (!track.indices.empty()) {
            CFDictionarySetValue(p, kDRIndexPointsKey, indices);
        }
        CF<DRTrackRef> native(DRTrackCreate(p, produce));
        audio.emplace(native, std::make_unique<Audio>(plan, track));
        order.push_back(native);
        CFArrayAppendValue(tracks, native);
    }
    check_cancel();
    status_check(DRBurnWriteLayout(burn, tracks), "Starting disc writing");
    wait_burn(burn, order);
}

// DiscRecording burns only within the capacity it reports, and its test flag
// does not promise to keep the laser off. The raw writer takes those writes on
// a drive that writes raw.
bool raw_preferred(
    std::uint64_t registry_id, const Json& media, const Json& request, const Plan& plan) {
    if (raw_required(plan, false) || past_capacity(media, plan)) {
        return true;
    }
    if (!request.at("simulate").get<bool>()) {
        return false;
    }
    auto mastering = mmc_facts(registry_id).mastering;
    return mastering && mastering->raw && mastering->test_write;
}
}  // namespace

std::string platform_write(const Json& request, const Plan& plan) {
    auto identifier = text(request, "device");
    auto device = open_device(identifier);
    auto media = inspect(device, registry(identifier));
    check_media(media, request, &plan);
    if (raw_preferred(registry(identifier), media, request, plan)) {
        MacTransport transport(registry(identifier));
        require_generation(device, request);
        write_raw(transport, plan, raw_write_request(request));
    } else {
        write_session_at_once(device, request, plan);
    }
    return completed_generation([&] { return media_generation(device); });
}

// DiscRecording burns only within the capacity it reports, so the raw writer's
// test write measures the disc.
Json platform_capacity(const Json& request) {
    auto identifier = text(request, "device");
    auto device = open_device(identifier);
    require_generation(device, request);
    if (!inspect(device, registry(identifier)).at("blank").get<bool>()) {
        throw std::runtime_error("Insert a blank CD-R or CD-RW to test its capacity");
    }
    MacTransport transport(registry(identifier));
    require_generation(device, request);
    return test_capacity_raw(transport, request);
}

void platform_erase(const Json& request) {
    auto device = open_device(text(request, "device"));
    check_media(inspect(device, registry(text(request, "device"))), request, nullptr);
    Exclusive ownership(device);
    require_generation(device, request);
    CF<DREraseRef> erase(DREraseCreate(device));
    auto props = properties();
    // A quick erase blanks the table of contents only, as EAC's Quick Erase.
    CFDictionarySetValue(props, kDREraseTypeKey,
        request.at("quick").get<bool>() ? kDREraseTypeQuick : kDREraseTypeComplete);
    DREraseSetProperties(erase, props);
    check_cancel();
    status_check(DREraseStart(erase), "Starting CD-RW erasure");
    // DiscRecording exposes no erase-abort API. Keep ownership until it settles,
    // even if the parent closes, rather than killing a physical erase halfway.
    for (;;) {
        CF<CFDictionaryRef> status(DREraseCopyStatus(erase));
        auto state = get(status, kDRStatusStateKey);
        if (state && CFEqual(state, kDRStatusStateDone)) {
            return;
        }
        if (state && CFEqual(state, kDRStatusStateFailed)) {
            throw std::runtime_error(failure(status));
        }
        progress("Erasing",
            static_cast<int>(numeric(get(status, kDRStatusPercentCompleteKey)) * 10000), 10000);
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
}
}  // namespace oac
