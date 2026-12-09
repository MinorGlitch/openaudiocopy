#include "mmc.hpp"
#include "raw_writer.hpp"
#include "windows_common.hpp"
#include <algorithm>
#include <functional>
#include <ocidl.h>
#include <optional>
#include <set>
#include <winioctl.h>

namespace oac {
namespace {
WindowsRecorder open_device(const std::string& identifier) {
    for (auto& item : windows_recorders()) {
        if (item.identifier == identifier) {
            return std::move(item);
        }
    }
    throw std::runtime_error("Optical recorder disconnected");
}
Json describe(const WindowsRecorder& device) {
    return {{"identifier", device.identifier}, {"name", device.name}};
}
Com<IDiscFormat2RawCD> format(const WindowsRecorder& device) {
    auto result = create<IDiscFormat2RawCD, MsftDiscFormat2RawCD>();
    checked(result->put_Recorder(device.recorder.Get()), "Selecting recorder");
    BString name(L"OpenAudioCopy");
    checked(result->put_ClientName(name.value), "Setting writing application");
    return result;
}
std::vector<LONG> sectors_per_second(IDiscFormat2RawCD* format) {
    SAFEARRAY* array = nullptr;
    checked(format->get_SupportedWriteSpeeds(&array), "Reading writing speeds");
    return numbers(array);
}
Com<IDiscRecorder2Ex> commands(const WindowsRecorder& device) {
    // The recorder's own handle, usable while IMAPI owns it exclusively.
    Com<IDiscRecorder2Ex> result;
    checked(device.recorder->QueryInterface(IID_PPV_ARGS(result.GetAddressOf())),
        "Opening recorder commands");
    return result;
}

// MMC commands through the recorder's own IMAPI handle. IMAPI delivers them
// while it holds the recorder for OpenAudioCopy, so the raw writer needs no
// pass-through or device lock of its own.
class ImapiTransport final : public mmc::Transport {
    Com<IDiscRecorder2Ex> recorder_;

public:
    explicit ImapiTransport(const WindowsRecorder& device) : recorder_(commands(device)) {}
    void execute(const mmc::Bytes& cdb, mmc::Direction direction, std::uint8_t* data,
        std::size_t size, std::chrono::milliseconds timeout, const char* operation) override {
        BYTE sense[18]{};
        auto command = const_cast<BYTE*>(cdb.data());
        auto length = static_cast<ULONG>(cdb.size());
        // IMAPI takes whole seconds.
        auto seconds =
            static_cast<ULONG>(std::max<std::int64_t>(1, (timeout.count() + 999) / 1000));
        auto bytes = static_cast<ULONG>(size);
        HRESULT result;
        if (direction == mmc::Direction::in) {
            ULONG fetched = 0;
            result = recorder_->SendCommandGetDataFromDevice(
                command, length, sense, seconds, data, bytes, &fetched);
        } else if (direction == mmc::Direction::out) {
            result = recorder_->SendCommandSendDataToDevice(
                command, length, sense, seconds, data, bytes);
        } else {
            result = recorder_->SendCommandNoData(command, length, sense, seconds);
        }
        command_checked(result, sense, operation);
    }
};

// The drive's own CD Mastering feature, which the raw writer depends on. None
// when the drive does not answer.
std::optional<mmc::Mastering> mastering(const WindowsRecorder& device) {
    try {
        ImapiTransport transport(device);
        return mmc::Drive(transport).mastering();
    } catch (const std::exception&) {
        return std::nullopt;
    }
}

// Whether the recorder writes raw CD images. IMAPI's raw-CD format judges a
// recorder only while a disc it can write is inserted: with a pressed CD it
// reports that disc as unsupported instead. The drive's CD Mastering feature
// then answers, as it does for OAC's own raw writer.
bool writes_raw(IDiscFormat2RawCD* format, const WindowsRecorder& device) {
    VARIANT_BOOL supported;
    HRESULT result = format->IsRecorderSupported(device.recorder.Get(), &supported);
    if (result == E_IMAPI_DF2RAW_MEDIA_IS_NOT_SUPPORTED) {
        auto drive = mastering(device);
        return drive && drive->raw;
    }
    checked(result, "Reading recorder support");
    return supported != VARIANT_FALSE;
}

mmc::DiscInformation disc_information(const WindowsRecorder& device) {
    struct Reply {
        BYTE* data = nullptr;
        ULONG received = 0;
        ~Reply() { CoTaskMemFree(data); }
    } reply;
    checked(commands(device)->GetDiscInformation(&reply.data, &reply.received),
        "Reading disc information");
    return mmc::parse_disc_information(reply.data, reply.received);
}

std::optional<mmc::Atip> atip(const WindowsRecorder& device) {
    ImapiTransport transport(device);
    return mmc::Drive(transport).atip();
}

// Display CD-R Information is a description; a drive that refuses these
// commands still allows writing, so its fields stay unknown.
Json details(const WindowsRecorder& device) {
    Json result = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}, {"sessions", 0}, {"last_track", 0}, {"next_lead_in", nullptr}};
    try {
        result = mmc::disc_details(disc_information(device));
    } catch (const std::exception&) {
    }
    try {
        if (auto value = atip(device)) {
            result["atip_lead_in"] = mmc::msf_text(value->lead_in);
        }
    } catch (const std::exception&) {
    }
    return result;
}

Json inspect(
    const WindowsRecorder& device, IDiscFormat2RawCD* format, const std::string& generation) {
    IMAPI_MEDIA_PHYSICAL_TYPE type;
    checked(format->get_CurrentPhysicalMediaType(&type), "Reading disc type");
    VARIANT_BOOL blank;
    checked(format->get_MediaPhysicallyBlank(&blank), "Reading blank disc state");
    // The latest lead-out start, for a blank disc and for one left open.
    std::int64_t capacity = 0;
    if (type == IMAPI_MEDIA_TYPE_CDR || type == IMAPI_MEDIA_TYPE_CDRW) {
        auto information = disc_information(device);
        if (information.status != mmc::DiscInformation::Status::finished) {
            capacity = information.last_lead_out;
        }
    }
    std::set<int> speeds;
    for (auto rate : sectors_per_second(format)) {
        if (rate > 0) {
            speeds.insert(static_cast<int>(static_cast<std::int64_t>(rate) * 2352 / 1000));
        }
    }
    SAFEARRAY* sectors = nullptr;
    checked(format->get_SupportedSectorTypes(&sectors), "Reading recording modes");
    auto types = numbers(sectors);
    bool raw =
        std::find(types.begin(), types.end(), IMAPI_FORMAT2_RAW_CD_SUBCODE_IS_RAW) != types.end();
    // IMAPI cannot test-write and stops at the capacity it reports. OAC's raw
    // writer does both on a drive that reports raw writing itself.
    auto direct = mastering(device);
    bool direct_test = direct && direct->raw && direct->test_write;
    Json result = {{"recorder", describe(device)}, {"generation", generation},
        {"kind", type == IMAPI_MEDIA_TYPE_CDROM  ? "CD-ROM"
                 : type == IMAPI_MEDIA_TYPE_CDR  ? "CD-R"
                 : type == IMAPI_MEDIA_TYPE_CDRW ? "CD-RW"
                                                 : "Other"},
        {"blank", blank != VARIANT_FALSE}, {"erasable", type == IMAPI_MEDIA_TYPE_CDRW},
        {"capacity", capacity}, {"speeds", speeds},
        {"capabilities",
            {{"cd_text", raw}, {"codes", raw}, {"indices", raw}, {"recorded_pregaps", raw},
                {"negative_prefix", false}, {"simulation", direct_test}, {"capacity_test", false},
                {"overburn", false}, {"short_tracks", nullptr},
                // The raw image holds the lead-in: its pointers leave the disc
                // open and number the tracks. IMAPI names where a later
                // session starts.
                {"leave_open", raw}, {"first_track_number", raw}, {"append_session", raw}}},
        {"details", details(device)}};
    if (direct) {
        result["capabilities"] = with_raw_capacity(result["capabilities"], *direct);
    }
    return result;
}

struct ProtectedMedia {
    // While IMAPI holds the recorder exclusively, it refuses every other
    // handle, so the media-change count is read before it takes the recorder
    // and after it lets go. This handle only pins the insertion meanwhile:
    // exclusive access allows its attributes-only access, and its protected
    // lock survives the native write or erase. Closing releases the lock.
    Handle handle;
    std::string generation;
    explicit ProtectedMedia(const WindowsRecorder& device)
        : handle(device.path, FILE_READ_ATTRIBUTES) {
        PREVENT_MEDIA_REMOVAL prevent{TRUE};
        DWORD received = 0;
        wincheck(DeviceIoControl(handle.value, IOCTL_STORAGE_EJECTION_CONTROL, &prevent,
                     sizeof(prevent), nullptr, 0, &received, nullptr),
            "Locking inserted disc");
        generation = media_generation(device);
    }
    ~ProtectedMedia() {
        PREVENT_MEDIA_REMOVAL allow{FALSE};
        DWORD received = 0;
        DeviceIoControl(handle.value, IOCTL_STORAGE_EJECTION_CONTROL, &allow, sizeof(allow),
            nullptr, 0, &received, nullptr);
        // Closing the handle also releases this caller's protected lock if the
        // explicit unlock failed (for example because the device disconnected).
    }
};
struct Exclusive {
    Com<IDiscRecorder2> device;
    explicit Exclusive(Com<IDiscRecorder2> recorder, bool dismount = false) : device(recorder) {
        BString name(L"OpenAudioCopy");
        checked(device->AcquireExclusiveAccess(dismount ? VARIANT_TRUE : VARIANT_FALSE, name.value),
            "Acquiring recorder exclusively");
    }
    ~Exclusive() { device->ReleaseExclusiveAccess(); }
};
struct Awake {
    EXECUTION_STATE previous = SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
    Awake() {
        if (!previous) {
            wincheck(FALSE, "Preventing sleep during writing");
        }
    }
    ~Awake() { SetThreadExecutionState(previous); }
};

class Events final : public IDispatch {
    std::atomic<ULONG> references_{1};
    IID id_;

public:
    std::function<void(DISPPARAMS&)> update;
    std::string failure;
    explicit Events(IID id) : id_(id) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void** value) override {
        if (!value) {
            return E_POINTER;
        }
        *value = nullptr;
        if (id != IID_IUnknown && id != IID_IDispatch && id != id_) {
            return E_NOINTERFACE;
        }
        *value = static_cast<IDispatch*>(this);
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++references_; }
    ULONG STDMETHODCALLTYPE Release() override {
        auto n = --references_;
        if (!n) {
            delete this;
        }
        return n;
    }
    HRESULT STDMETHODCALLTYPE GetTypeInfoCount(UINT* value) override {
        if (!value) {
            return E_POINTER;
        }
        *value = 0;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetTypeInfo(UINT, LCID, ITypeInfo**) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetIDsOfNames(REFIID, LPOLESTR*, UINT, LCID, DISPID*) override {
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE Invoke(
        DISPID, REFIID, LCID, WORD, DISPPARAMS* values, VARIANT*, EXCEPINFO*, UINT*) override {
        try {
            if (!values) {
                return E_POINTER;
            }
            update(*values);
            return S_OK;
        } catch (const std::exception& error) {
            failure = error.what();
            return E_FAIL;
        }
    }
};
struct Subscription {
    Com<IConnectionPoint> point;
    DWORD cookie = 0;
    Subscription(IUnknown* object, IID id, Events* events) {
        Com<IConnectionPointContainer> container;
        checked(object->QueryInterface(IID_PPV_ARGS(container.GetAddressOf())),
            "Connecting writing progress");
        checked(container->FindConnectionPoint(id, &point), "Connecting writing progress");
        checked(point->Advise(events, &cookie), "Connecting writing progress");
    }
    ~Subscription() {
        if (cookie) {
            point->Unadvise(cookie);
        }
    }
};

// IMAPI's raw image of the first session starts at its default origin; a
// later session's starts at the lead-in IMAPI names for it.
LeadIn session_lead_in(IDiscFormat2RawCD* format, const Plan& plan, bool leave_open) {
    LONG last_lead_out;
    checked(
        format->get_LastPossibleStartOfLeadout(&last_lead_out), "Checking prepared disc capacity");
    LeadIn lead_in{imapi_lead_in, leave_open, last_lead_out};
    if (!plan.session.first()) {
        LONG next;
        checked(format->get_StartOfNextSession(&next), "Finding the next session");
        if (next != plan.session.lead_in()) {
            throw std::runtime_error(
                "The disc's next session is no longer where it was; inspect it again");
        }
        lead_in.start = next;
    }
    return lead_in;
}

// IMAPI writes ordinary sessions; the raw writer takes a test write and a
// project past the disc's capacity.
bool direct_write(const Json& media, const Json& request, const Plan& plan) {
    return request.at("simulate").get<bool>() || past_capacity(media, plan);
}

void write(IDiscFormat2RawCD* format, const Plan& plan, const LeadIn& lead_in) {
    auto stream = raw_stream(plan, lead_in);
    Com<Events> events;
    events.Attach(new Events(__uuidof(DDiscFormat2RawCDEvents)));
    bool abort_sent = false;
    events->update = [format, &abort_sent](DISPPARAMS& args) {
        if (args.cArgs != 2 || args.rgvarg[0].vt != VT_DISPATCH || !args.rgvarg[0].pdispVal) {
            throw std::runtime_error("Invalid writing progress response");
        }
        Com<IDiscFormat2RawCDEventArgs> state;
        checked(args.rgvarg[0].pdispVal->QueryInterface(IID_PPV_ARGS(state.GetAddressOf())),
            "Reading writing progress");
        LONG start, written, count;
        IMAPI_FORMAT2_RAW_CD_WRITE_ACTION action;
        checked(state->get_StartLba(&start), "Reading progress start");
        checked(state->get_LastWrittenLba(&written), "Reading progress position");
        checked(state->get_SectorCount(&count), "Reading progress length");
        checked(state->get_CurrentAction(&action), "Reading progress stage");
        if (cancelled.load() && !abort_sent) {
            abort_sent = true;
            checked(format->CancelWrite(), "Cancelling disc writing");
        }
        // IMAPI reports its own buffer between the stream and the recorder.
        LONG used = 0, capacity = 0;
        int buffer = -1;
        if (SUCCEEDED(state->get_UsedSystemBuffer(&used)) &&
            SUCCEEDED(state->get_TotalSystemBuffer(&capacity)) && capacity > 0 && used >= 0) {
            buffer = static_cast<int>(100LL * std::min(used, capacity) / capacity);
        }
        progress(abort_sent                                            ? "Cancelling"
                 : action == IMAPI_FORMAT2_RAW_CD_WRITE_ACTION_WRITING ? "Writing"
                                                                       : "Finishing disc",
            std::max<LONG>(0, written - start + 1), std::max<LONG>(0, count), 0, buffer);
    };
    Subscription subscription(format, __uuidof(DDiscFormat2RawCDEvents), events.Get());
    check_cancel();
    HRESULT result = plan.session.first()
                         ? format->WriteMedia(stream.Get())
                         : format->WriteMedia2(stream.Get(), static_cast<LONG>(lead_in.start));
    if (FAILED(result) && abort_sent) {
        throw Cancelled();
    }
    checked(result, "Writing audio CD");
    if (!events->failure.empty()) {
        emit({{"event", "warning"}, {"message", events->failure}});
    }
}
}  // namespace

Json platform_discover() {
    Apartment apartment;
    Json result = Json::array();
    for (const auto& device : windows_recorders()) {
        auto raw = format(device);
        if (writes_raw(raw.Get(), device)) {
            result.push_back(describe(device));
        }
    }
    return result;
}
Json platform_inspect(const std::string& identifier) {
    Apartment apartment;
    auto device = open_device(identifier);
    auto raw = format(device);
    auto generation = media_generation(device);
    auto result = inspect(device, raw.Get(), generation);
    if (media_generation(device) != generation) {
        throw std::runtime_error("The inserted disc changed during inspection");
    }
    return result;
}
void platform_validate(const Plan& plan) {
    RawImage image(plan, LeadIn{plan.session.first() ? imapi_lead_in : plan.session.lead_in()});
}

namespace {
// Write the disc while IMAPI holds the recorder exclusively.
void write_owned(const WindowsRecorder& device, const ProtectedMedia& media, const Json& request,
    const Plan& plan) {
    Exclusive ownership(device.recorder);
    Awake awake;
    auto raw = format(device);
    auto described = inspect(device, raw.Get(), media.generation);
    check_media(described, request, &plan);
    if (direct_write(described, request, plan)) {
        ImapiTransport transport(device);
        write_raw(transport, plan, raw_write_request(request));
        return;
    }
    checked(raw->PrepareMedia(), "Preparing recorder");
    struct Release {
        IDiscFormat2RawCD* value;
        ~Release() {
            if (value) {
                value->ReleaseMedia();
            }
        }
    } release{raw.Get()};
    auto lead_in = session_lead_in(raw.Get(), plan, request.at("leave_open").get<bool>());
    if (plan.lead_out > lead_in.last_lead_out) {
        throw std::runtime_error("The disc project exceeds the prepared medium's capacity");
    }
    checked(raw->put_RequestedSectorType(IMAPI_FORMAT2_RAW_CD_SUBCODE_IS_RAW),
        "Selecting full subchannel recording");
    checked(raw->put_BufferUnderrunFreeDisabled(VARIANT_FALSE), "Enabling buffer protection");
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    if (speed) {
        auto rates = sectors_per_second(raw.Get());
        auto found = std::find_if(rates.begin(), rates.end(),
            [speed](LONG rate) { return static_cast<std::int64_t>(rate) * 2352 / 1000 == speed; });
        if (found == rates.end()) {
            throw std::runtime_error("The writing speed is no longer available");
        }
        checked(raw->SetWriteSpeed(*found, VARIANT_FALSE), "Selecting writing speed");
    }
    write(raw.Get(), plan, lead_in);
    progress("Finishing disc");
    HRESULT finished = raw->ReleaseMedia();
    release.value = nullptr;
    checked(finished, "Closing the audio session");
}
}  // namespace

std::string platform_write(const Json& request, const Plan& plan) {
    Apartment apartment;
    auto device = open_device(text(request, "device"));
    ProtectedMedia media(device);
    write_owned(device, media, request, plan);
    // IMAPI has released the recorder, so the count can be read again.
    return completed_generation([&] { return media_generation(device); });
}

// IMAPI cannot test-write, so the raw writer's test write measures the disc
// while IMAPI holds the recorder.
Json platform_capacity(const Json& request) {
    Apartment apartment;
    auto device = open_device(text(request, "device"));
    ProtectedMedia media(device);
    if (media.generation != text(request, "generation")) {
        throw std::runtime_error("The disc was removed or replaced; inspect it again");
    }
    Exclusive ownership(device.recorder);
    Awake awake;
    auto raw = format(device);
    if (!inspect(device, raw.Get(), media.generation).at("blank").get<bool>()) {
        throw std::runtime_error("Insert a blank CD-R or CD-RW to test its capacity");
    }
    ImapiTransport transport(device);
    return test_capacity_raw(transport, request);
}

void platform_erase(const Json& request) {
    Apartment apartment;
    auto device = open_device(text(request, "device"));
    ProtectedMedia media(device);
    auto raw = format(device);
    // Validate the approved medium before dismounting a filesystem. The tray
    // guard retains this insertion throughout the ownership handoff.
    check_media(inspect(device, raw.Get(), media.generation), request, nullptr);
    Exclusive ownership(device.recorder, true);
    Awake awake;
    auto erase = create<IDiscFormat2Erase, MsftDiscFormat2Erase>();
    checked(erase->put_Recorder(device.recorder.Get()), "Selecting CD-RW recorder");
    // A quick erase blanks the table of contents only, as EAC's Quick Erase.
    auto quick = request.at("quick").get<bool>();
    checked(erase->put_FullErase(quick ? VARIANT_FALSE : VARIANT_TRUE),
        quick ? "Selecting quick erasure" : "Selecting complete erasure");
    BString name(L"OpenAudioCopy");
    checked(erase->put_ClientName(name.value), "Setting erasing application");
    Com<Events> events;
    events.Attach(new Events(__uuidof(DDiscFormat2EraseEvents)));
    events->update = [](DISPPARAMS& args) {
        if (args.cArgs != 3 || args.rgvarg[0].vt != VT_I4 || args.rgvarg[1].vt != VT_I4) {
            throw std::runtime_error("Invalid erasing progress response");
        }
        progress("Erasing", args.rgvarg[1].lVal, args.rgvarg[0].lVal);
    };
    Subscription subscription(erase.Get(), __uuidof(DDiscFormat2EraseEvents), events.Get());
    check_cancel();
    // IMAPI exposes no cancel method for an erase. Wait for it to settle.
    checked(erase->EraseMedia(), "Erasing CD-RW");
}
}  // namespace oac
