#include "windows_common.hpp"
#include "raw_image.hpp"
#include <ocidl.h>
#include <winioctl.h>
#include <algorithm>
#include <functional>
#include <set>

namespace oac {
namespace {
WindowsRecorder open_device(const std::string& identifier) {
    for (auto& item : windows_recorders()) if (item.identifier == identifier) return std::move(item);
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
struct DiscInformation {
    BYTE* data = nullptr;
    ULONG received = 0;
    ~DiscInformation() { CoTaskMemFree(data); }
};
void read_disc_information(const WindowsRecorder& device, DiscInformation& information) {
    // Use the recorder's own handle, including while IMAPI owns it exclusively.
    Com<IDiscRecorder2Ex> commands;
    checked(device.recorder->QueryInterface(IID_PPV_ARGS(commands.GetAddressOf())),
        "Opening recorder commands");
    checked(commands->GetDiscInformation(&information.data, &information.received),
        "Reading disc information");
}
LONG blank_capacity(const WindowsRecorder& device) {
    DiscInformation information;
    read_disc_information(device, information);
    return disc_capacity(information.data, information.received);
}
Json read_atip_lead_in(const WindowsRecorder& device) {
    Com<IDiscRecorder2Ex> commands;
    checked(device.recorder->QueryInterface(IID_PPV_ARGS(commands.GetAddressOf())),
        "Opening recorder commands");
    // READ TOC/PMA/ATIP: MSF addresses, ATIP format, 28-byte allocation.
    BYTE cdb[10] = {0x43, 0x02, 0x04, 0, 0, 0, 0, 0, 28, 0};
    BYTE sense[18]{};
    BYTE data[28]{};
    ULONG fetched = 0;
    checked(commands->SendCommandGetDataFromDevice(cdb, sizeof(cdb), sense, 10,
        data, sizeof(data), &fetched), "Reading the disc's ATIP");
    return atip_lead_in(data, fetched);
}
// Display CD-R Information is a description; a drive that refuses these
// commands still allows writing, so its fields stay unknown.
Json details(const WindowsRecorder& device) {
    Json result = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}};
    try {
        DiscInformation information;
        read_disc_information(device, information);
        result = disc_details(information.data, information.received);
    } catch (const std::exception&) {}
    try {
        result["atip_lead_in"] = read_atip_lead_in(device);
    } catch (const std::exception&) {}
    return result;
}
Json inspect(const WindowsRecorder& device, IDiscFormat2RawCD* format, const std::string& generation) {
    IMAPI_MEDIA_PHYSICAL_TYPE type;
    checked(format->get_CurrentPhysicalMediaType(&type), "Reading disc type");
    VARIANT_BOOL blank;
    checked(format->get_MediaPhysicallyBlank(&blank), "Reading blank disc state");
    LONG capacity = 0;
    if (blank && (type == IMAPI_MEDIA_TYPE_CDR || type == IMAPI_MEDIA_TYPE_CDRW))
        capacity = blank_capacity(device);
    std::set<int> speeds;
    for (auto rate : sectors_per_second(format)) if (rate > 0) speeds.insert(static_cast<int>(static_cast<std::int64_t>(rate) * 2352 / 1000));
    SAFEARRAY* sectors = nullptr;
    checked(format->get_SupportedSectorTypes(&sectors), "Reading recording modes");
    auto types = numbers(sectors);
    bool raw = std::find(types.begin(), types.end(), IMAPI_FORMAT2_RAW_CD_SUBCODE_IS_RAW) != types.end();
    return {{"recorder", describe(device)}, {"generation", generation},
        {"kind", type == IMAPI_MEDIA_TYPE_CDROM ? "CD-ROM" :
            type == IMAPI_MEDIA_TYPE_CDR ? "CD-R" : type == IMAPI_MEDIA_TYPE_CDRW ? "CD-RW" : "Other"},
        {"blank", blank != VARIANT_FALSE}, {"erasable", type == IMAPI_MEDIA_TYPE_CDRW},
        {"capacity", capacity}, {"speeds", speeds}, {"capabilities", {
            {"cd_text", raw}, {"codes", raw}, {"indices", raw},
            {"recorded_pregaps", raw}, {"negative_prefix", false}, {"simulation", false},
            {"capacity_test", false}}},
        {"details", details(device)}};
}

struct ProtectedMedia {
    // CHECK_VERIFY2 cannot run on another handle after IMAPI takes ownership.
    // Pin the insertion first; this handle's protected lock survives until the
    // native write/erase and IMAPI release finish. Closing releases this lock.
    Handle handle;
    std::string generation;
    explicit ProtectedMedia(const WindowsRecorder& device) : handle(device.path, FILE_READ_ATTRIBUTES) {
        PREVENT_MEDIA_REMOVAL prevent{TRUE};
        DWORD received = 0;
        wincheck(DeviceIoControl(handle.value, IOCTL_STORAGE_EJECTION_CONTROL,
            &prevent, sizeof(prevent), nullptr, 0, &received, nullptr), "Locking inserted disc");
        generation = media_generation(device);
    }
    ~ProtectedMedia() {
        PREVENT_MEDIA_REMOVAL allow{FALSE};
        DWORD received = 0;
        DeviceIoControl(handle.value, IOCTL_STORAGE_EJECTION_CONTROL,
            &allow, sizeof(allow), nullptr, 0, &received, nullptr);
        // Closing the handle also releases this caller's protected lock if the
        // explicit unlock failed (for example because the device disconnected).
    }
};
struct Exclusive {
    Com<IDiscRecorder2> device;
    explicit Exclusive(Com<IDiscRecorder2> recorder, bool dismount = false) : device(recorder) {
        BString name(L"OpenAudioCopy");
        checked(device->AcquireExclusiveAccess(dismount ? VARIANT_TRUE : VARIANT_FALSE,
            name.value), "Acquiring recorder exclusively");
    }
    ~Exclusive() { device->ReleaseExclusiveAccess(); }
};
struct Awake {
    EXECUTION_STATE previous = SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
    Awake() { if (!previous) wincheck(FALSE, "Preventing sleep during writing"); }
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
        if (!value) return E_POINTER;
        *value = nullptr;
        if (id != IID_IUnknown && id != IID_IDispatch && id != id_) return E_NOINTERFACE;
        *value = static_cast<IDispatch*>(this); AddRef(); return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++references_; }
    ULONG STDMETHODCALLTYPE Release() override { auto n = --references_; if (!n) delete this; return n; }
    HRESULT STDMETHODCALLTYPE GetTypeInfoCount(UINT* value) override { if (!value) return E_POINTER; *value = 0; return S_OK; }
    HRESULT STDMETHODCALLTYPE GetTypeInfo(UINT, LCID, ITypeInfo**) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetIDsOfNames(REFIID, LPOLESTR*, UINT, LCID, DISPID*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE Invoke(DISPID, REFIID, LCID, WORD, DISPPARAMS* values, VARIANT*, EXCEPINFO*, UINT*) override {
        try {
            if (!values) return E_POINTER;
            update(*values);
            return S_OK;
        } catch (const std::exception& error) { failure = error.what(); return E_FAIL; }
    }
};
struct Subscription {
    Com<IConnectionPoint> point;
    DWORD cookie = 0;
    Subscription(IUnknown* object, IID id, Events* events) {
        Com<IConnectionPointContainer> container;
        checked(object->QueryInterface(IID_PPV_ARGS(container.GetAddressOf())), "Connecting writing progress");
        checked(container->FindConnectionPoint(id, &point), "Connecting writing progress");
        checked(point->Advise(events, &cookie), "Connecting writing progress");
    }
    ~Subscription() { if (cookie) point->Unadvise(cookie); }
};

void write(IDiscFormat2RawCD* format, const Plan& plan) {
    auto stream = raw_stream(plan);
    Com<Events> events;
    events.Attach(new Events(__uuidof(DDiscFormat2RawCDEvents)));
    bool abort_sent = false;
    events->update = [format, &abort_sent](DISPPARAMS& args) {
        if (args.cArgs != 2 || args.rgvarg[0].vt != VT_DISPATCH || !args.rgvarg[0].pdispVal)
            throw std::runtime_error("Invalid writing progress response");
        Com<IDiscFormat2RawCDEventArgs> state;
        checked(args.rgvarg[0].pdispVal->QueryInterface(IID_PPV_ARGS(state.GetAddressOf())), "Reading writing progress");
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
        progress(abort_sent ? "Cancelling" : action == IMAPI_FORMAT2_RAW_CD_WRITE_ACTION_WRITING ?
            "Writing" : "Finishing disc", std::max<LONG>(0, written - start + 1), std::max<LONG>(0, count));
    };
    Subscription subscription(format, __uuidof(DDiscFormat2RawCDEvents), events.Get());
    check_cancel();
    HRESULT result = format->WriteMedia(stream.Get());
    if (FAILED(result) && abort_sent) throw Cancelled();
    checked(result, "Writing audio CD");
    if (!events->failure.empty()) emit({{"event", "warning"}, {"message", events->failure}});
}
} // namespace

Json platform_discover() {
    Apartment apartment;
    Json result = Json::array();
    for (const auto& device : windows_recorders()) {
        auto raw = format(device);
        VARIANT_BOOL supported;
        checked(raw->IsRecorderSupported(device.recorder.Get(), &supported), "Reading recorder support");
        if (supported) result.push_back(describe(device));
    }
    return result;
}
Json platform_inspect(const std::string& identifier) {
    Apartment apartment;
    auto device = open_device(identifier);
    auto raw = format(device);
    auto generation = media_generation(device);
    auto result = inspect(device, raw.Get(), generation);
    if (media_generation(device) != generation)
        throw std::runtime_error("The inserted disc changed during inspection");
    return result;
}
void platform_validate(const Plan& plan) { RawImage image(plan); }

std::string platform_write(const Json& request, const Plan& plan) {
    Apartment apartment;
    auto device = open_device(text(request, "device"));
    ProtectedMedia media(device);
    Exclusive ownership(device.recorder);
    Awake awake;
    auto raw = format(device);
    check_media(inspect(device, raw.Get(), media.generation), request, &plan);
    checked(raw->PrepareMedia(), "Preparing recorder");
    struct Release { IDiscFormat2RawCD* value; ~Release() { if (value) value->ReleaseMedia(); } } release{raw.Get()};
    LONG leadout;
    checked(raw->get_LastPossibleStartOfLeadout(&leadout), "Checking prepared disc capacity");
    if (plan.lead_out > leadout)
        throw std::runtime_error("The disc project exceeds the prepared medium's capacity");
    checked(raw->put_RequestedSectorType(IMAPI_FORMAT2_RAW_CD_SUBCODE_IS_RAW), "Selecting full subchannel recording");
    checked(raw->put_BufferUnderrunFreeDisabled(VARIANT_FALSE), "Enabling buffer protection");
    auto speed = integer(request, "speed_kbps", 0, 1000000);
    if (speed) {
        auto rates = sectors_per_second(raw.Get());
        auto found = std::find_if(rates.begin(), rates.end(), [speed](LONG rate) {
            return static_cast<std::int64_t>(rate) * 2352 / 1000 == speed;
        });
        if (found == rates.end()) throw std::runtime_error("The writing speed is no longer available");
        checked(raw->SetWriteSpeed(*found, VARIANT_FALSE), "Selecting writing speed");
    }
    write(raw.Get(), plan);
    progress("Finishing disc");
    HRESULT finished = raw->ReleaseMedia();
    release.value = nullptr;
    checked(finished, "Closing the audio session");
    return completed_generation([&] { return media_generation(device); });
}

Json platform_capacity(const Json&) {
    // IMAPI writes audio only up to the capacity it reports and cannot
    // simulate a write, so it cannot measure overburn.
    throw std::runtime_error("Testing a disc's capacity is not available on Windows");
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
        if (args.cArgs != 3 || args.rgvarg[0].vt != VT_I4 || args.rgvarg[1].vt != VT_I4)
            throw std::runtime_error("Invalid erasing progress response");
        progress("Erasing", args.rgvarg[1].lVal, args.rgvarg[0].lVal);
    };
    Subscription subscription(erase.Get(), __uuidof(DDiscFormat2EraseEvents), events.Get());
    check_cancel();
    // IMAPI exposes no cancel method for an erase. Wait for it to settle.
    checked(erase->EraseMedia(), "Erasing CD-RW");
}
} // namespace oac
