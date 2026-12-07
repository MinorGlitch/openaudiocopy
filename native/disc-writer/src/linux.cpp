// Linux recorders: libburn discovers them, describes the disc, erases and
// tests capacity, and writes a first session at once. OpenAudioCopy's own raw
// writer takes what libburn cannot write exactly: a later session, tracks
// under four seconds and audio before sector zero.
#include "libburn.hpp"
#include "linux_device.hpp"
#include "linux_scsi.hpp"
#include "raw_writer.hpp"

namespace oac {
namespace {
// EAC's Display CD-R Information and an open disc's sessions, read before
// libburn takes the drive. Null where the drive gives no answer.
Json disc_details(const std::string& path) {
    Json details = {{"status", nullptr}, {"used", nullptr}, {"disc_type", nullptr},
        {"atip_lead_in", nullptr}, {"sessions", 0}, {"last_track", 0}, {"next_lead_in", nullptr}};
    // The details are optional: a drive that cannot report them still writes,
    // and the fields it could not report stay null.
    best_effort([&] {
        LinuxTransport transport(path, LinuxTransport::Access::inspect);
        mmc::Drive drive(transport);
        details = mmc::disc_details(drive.disc_information());
        if (auto atip = drive.atip()) {
            details["atip_lead_in"] = mmc::msf_text(atip->lead_in);
        }
    });
    return details;
}

Json describe_media(const std::string& path) {
    auto details = disc_details(path);
    auto media = libburn::inspect(path);
    auto mastering = media.at("mastering").get<int>();
    if (mastering >= 0) {
        media["capabilities"] = with_raw(
            media["capabilities"], mmc::parse_mastering(static_cast<std::uint8_t>(mastering)));
    }
    if (details["used"].is_null() && details["status"] != nullptr) {
        details["used"] = media["used"];
    }
    media.erase("mastering");
    media.erase("used");
    media["details"] = details;
    return media;
}

std::string approved_generation(const Json& request) {
    return request.at("generation").get<std::string>();
}
}  // namespace

Json platform_discover() {
    libburn::Library library;
    return libburn::discover();
}

Json platform_inspect(const std::string& identifier) {
    libburn::Library library;
    return describe_media(linux_device::path(identifier));
}

void platform_validate(const Plan& plan) {
    libburn::Library library;
    libburn::validate(plan);
}

Json platform_text_packs(const Plan& plan) {
    libburn::Library library;
    return libburn::text_packs(plan);
}

std::string platform_write(const Json& request, const Plan& plan) {
    auto path = linux_device::path(text(request, "device"));
    auto generation = approved_generation(request);
    {
        libburn::Library library;
        check_media(describe_media(path), request, &plan);
    }
    // libburn starts the track numbers wherever it is asked to.
    if (raw_required(plan, true)) {
        LinuxTransport transport(path, LinuxTransport::Access::exclusive);
        if (linux_device::generation(path) != generation) {
            throw std::runtime_error("The disc was removed or replaced; inspect it again");
        }
        write_raw(transport, plan, raw_write_request(request));
    } else {
        libburn::Library library;
        libburn::write(path, generation, request, plan);
    }
    return completed_generation([&] { return linux_device::generation(path); });
}

Json platform_capacity(const Json& request) {
    libburn::Library library;
    auto path = linux_device::path(text(request, "device"));
    return libburn::capacity(path, approved_generation(request), request);
}

void platform_erase(const Json& request) {
    libburn::Library library;
    auto path = linux_device::path(text(request, "device"));
    check_media(describe_media(path), request, nullptr);
    libburn::erase(path, request.at("quick").get<bool>());
}
}  // namespace oac
