#include "raw_image.hpp"
#include "writer.hpp"
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <thread>

namespace {
// The lead-in an offline render uses: IMAPI's origin for a first session, or
// what the request names, as a drive would report it.
oac::LeadIn requested_lead_in(const oac::Json& request, const oac::Plan& plan) {
    using namespace oac;
    LeadIn lead_in{plan.session.first() ? imapi_lead_in : plan.session.lead_in()};
    if (!request.contains("lead_in")) {
        return lead_in;
    }
    const auto& value = request.at("lead_in");
    lead_in.start = integer(value, "start", -45000, plan.session.program - 1);
    lead_in.leave_open = value.at("leave_open").get<bool>();
    lead_in.last_lead_out = integer(value, "last_lead_out", 0, msf_cycle);
    lead_in.disc_lead_in = integer(value, "disc_lead_in", -45000, -1);
    lead_in.writing_power = static_cast<int>(integer(value, "writing_power", -1, 255));
    return lead_in;
}

template <typename Character>
int serve(int argc, Character** argv) {
    using namespace oac;
    try {
#ifdef SIGPIPE
        // A vanished parent must not terminate an active recorder. emit() then
        // drops the events nobody reads, and the operation runs to its end.
        if (std::signal(SIGPIPE, SIG_IGN) == SIG_ERR) {
            throw std::runtime_error("Cannot configure recorder pipe handling");
        }
#endif
#ifndef _WIN32
        // An interrupt or a session ending must not kill a helper that owns a
        // recorder: the drive would keep its tray locked. Treat these like the
        // parent's request, so the backend settles and releases the drive.
        for (int number : {SIGINT, SIGTERM, SIGHUP}) {
            if (std::signal(number, [](int) { cancelled.store(true); }) == SIG_ERR) {
                throw std::runtime_error("Cannot configure recorder signal handling");
            }
        }
#endif
        if (argc == 2 && std::filesystem::path(argv[1]) == "--version") {
            emit({{"event", "version"}, {"protocol", 1}});
            return 0;
        }
        if (argc != 2) {
            throw std::runtime_error("Expected a writing request file");
        }
        auto path = std::filesystem::path(argv[1]);
        // A writing request is a few kilobytes of JSON; refuse anything near a megabyte.
        if (std::filesystem::file_size(path) > std::uintmax_t{1} << 20U) {
            throw std::runtime_error("Writing request exceeds the size limit");
        }
        std::ifstream input(path, std::ios::binary);
        Json request = Json::parse(input, [](int depth, Json::parse_event_t, Json&) {
            if (depth > 16) {
                throw std::runtime_error("Writing request is too deeply nested");
            }
            return true;
        });
        if (integer(request, "protocol", 1, 1) != 1) {
            return 1;
        }
        auto command = text(request, "command", 32);

        // The helper owns this thread until process exit. Only an explicit
        // "cancel" line cancels. EOF means the parent is gone: a CD-R aborted
        // mid-write is ruined, so the operation finishes and closes the disc.
        std::thread([] {
            char buffer[65];
            while (std::cin.getline(buffer, sizeof(buffer))) {
                std::string line(buffer);
                if (line == "cancel") {
                    cancelled.store(true);
                    return;
                }
            }
        }).detach();
        if (command == "discover") {
            emit({{"event", "result"}, {"value", platform_discover()}});
        } else if (command == "inspect") {
            emit(
                {{"event", "result"}, {"value", platform_inspect(text(request, "device", 32768))}});
        } else if (command == "render-sectors") {
            auto plan = parse_plan(request.at("plan"));
            validate_pcm(plan);
            RawImage image(plan, requested_lead_in(request, plan));
            const auto& requested = request.at("sectors");
            if (!requested.is_array() || requested.size() > 8) {
                throw std::runtime_error("Request up to eight raw sectors at a time");
            }
            Json result = Json::array();
            constexpr char hex[] = "0123456789abcdef";
            for (const auto& position : requested) {
                Json item = {{"position", position}};
                auto sector =
                    integer(item, "position", image.first_sector(), image.end_sector() - 1);
                std::array<char, RawImage::block_bytes> block;
                image.read_sectors(sector, 1, block.data());
                std::string bytes;
                for (char byte : block) {
                    auto value = static_cast<unsigned char>(byte);
                    bytes += hex[value >> 4];
                    bytes += hex[value & 15];
                }
                result.push_back(bytes);
            }
            emit({{"event", "result"}, {"value", result}});
#ifdef __linux__
        } else if (command == "cd-text-packs") {
            auto plan = parse_plan(request.at("plan"));
            validate_pcm(plan);
            emit({{"event", "result"}, {"value", platform_text_packs(plan)}});
#endif
        } else if (command == "write" || command == "validate") {
            auto plan = parse_plan(request.at("plan"));
            validate_pcm(plan);
            platform_validate(plan);
            Json result = {{"complete", true}};
            if (command == "write") {
                result["generation"] = platform_write(request, plan);
            }
            emit({{"event", "result"}, {"value", result}});
        } else if (command == "erase") {
            platform_erase(request);
            emit({{"event", "result"}, {"value", {{"complete", true}}}});
        } else if (command == "capacity") {
            emit({{"event", "result"}, {"value", platform_capacity(request)}});
        } else {
            throw std::runtime_error("Unknown writing command");
        }
        return 0;
    } catch (const Cancelled&) {
        emit({{"event", "cancelled"}});
        return 2;
    } catch (const std::exception& error) {
        emit({{"event", "error"}, {"message", error.what()}});
        return 1;
    }
}

// The cancellation thread stays blocked reading stdin while the parent keeps
// that pipe open, and it holds the stream lock exit() takes to flush stdio.
// Every recorder object is destroyed by now, so leave without that flush.
[[noreturn]] void leave(int code) {
    std::cout.flush();
    std::fflush(stdout);
    std::_Exit(code);
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    int code = 1;
    oac::best_effort([&] { code = serve(argc, argv); });
    leave(code);
}
