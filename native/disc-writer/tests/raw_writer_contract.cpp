// No recorder access: the raw writer's commands, against a drive that answers
// as a blank CD-R does.
#include "raw_writer.hpp"
#include "raw_image.hpp"
#include <cstdio>
#include <filesystem>
#include <fstream>

namespace {
using oac::mmc::Bytes;
using oac::mmc::Direction;

void require(bool condition, const char* what) {
    if (!condition) throw std::runtime_error(std::string("Raw writer contract: ") + what);
}

class BlankDisc final : public oac::mmc::Transport {
public:
    std::vector<std::pair<std::int64_t, int>> writes;
    Bytes parameters;
    std::vector<bool> tray;
    std::vector<std::uint8_t> opcodes;
    bool busy_once = true;

    void execute(const Bytes& cdb, Direction, std::uint8_t* data, std::size_t size,
                 std::chrono::milliseconds, const char* operation) override {
        opcodes.push_back(cdb[0]);
        switch (cdb[0]) {
        case 0x46: // GET CONFIGURATION: CD Mastering with raw and raw multi-session
            data[9] = 0x2e; data[11] = 4; data[12] = 0x3d;
            break;
        case 0x51: // READ DISC INFORMATION: blank, lead-in 97:26:66
            data[1] = 32; data[4] = 1; data[5] = 1; data[6] = 1;
            data[17] = 97; data[18] = 26; data[19] = 66;
            data[21] = 79; data[22] = 59; data[23] = 74;
            break;
        case 0x43: // ATIP
            data[1] = 26; data[4] = 0xd5;
            data[8] = 97; data[9] = 26; data[10] = 66;
            data[12] = 79; data[13] = 59; data[14] = 74;
            break;
        case 0x5a: { // MODE SENSE: write parameters page
            Bytes reply(8 + 52);
            reply[1] = static_cast<std::uint8_t>(reply.size() - 2);
            reply[8] = 0x05; reply[9] = 50;
            std::copy_n(reply.begin(), std::min(size, reply.size()), data);
            break;
        }
        case 0x55:
            parameters.assign(data + 8, data + size);
            break;
        case 0x1e:
            tray.push_back(cdb[4] & 1);
            break;
        case 0x2a: {
            if (busy_once) {
                busy_once = false;
                throw oac::mmc::CommandError(operation, oac::mmc::Sense{2, 4, 8});
            }
            auto lba = static_cast<std::int32_t>(
                (cdb[2] << 24) | (cdb[3] << 16) | (cdb[4] << 8) | cdb[5]);
            writes.emplace_back(lba, (cdb[7] << 8) | cdb[8]);
            require(size == static_cast<std::size_t>(writes.back().second) * 2448, "block size");
            break;
        }
        default:
            break;
        }
    }
};

oac::Plan plan(const std::filesystem::path& pcm) {
    {
        std::ofstream file(pcm, std::ios::binary);
        std::vector<char> silence(450 * 2352);
        file.write(silence.data(), static_cast<std::streamsize>(silence.size()));
    }
    oac::Json track = {{"start", -150}, {"index_one", 0}, {"end", 300}, {"indices", oac::Json::array()},
        {"title", ""}, {"performer", ""}, {"composer", ""}, {"isrc", ""},
        {"pre_emphasis", false}, {"copy_permitted", false}};
    return oac::parse_plan({{"pcm", pcm.string()}, {"lead_out", 300}, {"short_tracks", false},
        {"session", {{"number", 1}, {"first_track", 1}, {"program", -150}}},
        {"title", ""}, {"performer", ""}, {"composer", ""}, {"catalog", ""},
        {"tracks", oac::Json::array({track})}});
}
} // namespace

int main() {
    try {
        auto pcm = std::filesystem::temp_directory_path() / "oac-raw-writer-contract.pcm";
        auto session = plan(pcm);
        BlankDisc drive;
        oac::write_raw(drive, session, {false, true, 0});
        std::filesystem::remove(pcm);

        // From the ATIP's lead-in, without a gap, to the end of the lead-out.
        require(drive.writes.front().first == -11634, "starts at the lead-in");
        std::int64_t next = -11634;
        for (const auto& [lba, count] : drive.writes) {
            require(lba == next, "contiguous writes");
            next += count;
        }
        require(next == 300 + 6750, "ends with the lead-out");

        require(drive.parameters.size() == 52 && drive.parameters[2] == 0x43, "raw write type");
        require(drive.parameters[3] == 0xc0 && drive.parameters[4] == 0x03, "open, raw P-W");
        require(drive.tray == std::vector<bool>{true, false}, "tray held for the write");
        require(drive.opcodes.back() == 0x00 || drive.opcodes.back() == 0x1e, "settles at the end");
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
    return 0;
}
