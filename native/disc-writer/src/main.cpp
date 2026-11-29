#include "writer.hpp"
#include "raw_image.hpp"
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <thread>

namespace {
template <typename Character>
int serve(int argc, Character** argv) {
    using namespace oac;
    try {
#ifdef SIGPIPE
        // A vanished parent must not terminate an active recorder. Failed writes
        // request cancellation in emit(); the backend still owns finalization.
        if (std::signal(SIGPIPE, SIG_IGN) == SIG_ERR)
            throw std::runtime_error("Cannot configure recorder pipe handling");
#endif
        if (argc == 2 && std::filesystem::path(argv[1]) == "--version") {
            emit({{"event", "version"}, {"protocol", 1}});
            return 0;
        }
        if (argc != 2) throw std::runtime_error("Expected a writing request file");
        auto path = std::filesystem::path(argv[1]);
        if (std::filesystem::file_size(path) > 1024 * 1024)
            throw std::runtime_error("Writing request exceeds the size limit");
        std::ifstream input(path, std::ios::binary);
        Json request = Json::parse(input, [](int depth, Json::parse_event_t, Json&) {
            if (depth > 16) throw std::runtime_error("Writing request is too deeply nested");
            return true;
        });
        if (integer(request, "protocol", 1, 1) != 1) return 1;
        auto command = text(request, "command", 32);

        // The helper owns this thread until process exit. EOF means the parent
        // disappeared, so a running operation must begin cooperative cancellation.
        std::thread([] {
            char buffer[65];
            while (std::cin.getline(buffer, sizeof(buffer))) {
                std::string line(buffer);
                if (line == "cancel") { cancelled.store(true); return; }
            }
            cancelled.store(true);
        }).detach();
        if (command == "discover") {
            emit({{"event", "result"}, {"value", platform_discover()}});
        } else if (command == "inspect") {
            emit({{"event", "result"}, {"value", platform_inspect(text(request, "device", 32768))}});
        } else if (command == "render-sectors") {
            auto plan = parse_plan(request.at("plan"));
            validate_pcm(plan);
            RawImage image(plan);
            const auto& requested = request.at("sectors");
            if (!requested.is_array() || requested.size() > 8)
                throw std::runtime_error("Request up to eight raw sectors at a time");
            Json result = Json::array();
            constexpr char hex[] = "0123456789abcdef";
            for (const auto& position : requested) {
                Json item = {{"position", position}};
                auto sector = integer(item, "position", RawImage::first_sector, plan.lead_out + 6749);
                std::array<char, RawImage::block_bytes> block;
                image.read((sector - RawImage::first_sector) * RawImage::block_bytes, block.data(), block.size());
                std::string bytes;
                for (unsigned char value : block) { bytes += hex[value >> 4]; bytes += hex[value & 15]; }
                result.push_back(bytes);
            }
            emit({{"event", "result"}, {"value", result}});
        } else if (command == "write" || command == "validate") {
            auto plan = parse_plan(request.at("plan"));
            validate_pcm(plan);
            platform_validate(plan);
            Json result = {{"complete", true}};
            if (command == "write") result["generation"] = platform_write(request, plan);
            emit({{"event", "result"}, {"value", result}});
        } else if (command == "erase") {
            platform_erase(request);
            emit({{"event", "result"}, {"value", {{"complete", true}}}});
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
} // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    leave(serve(argc, argv));
}
