// Exercise the private production callback and Apple's real offline consumer.
// Including the implementation avoids exporting a test-only recorder API.
#include "../src/macos.cpp"  // NOLINT(bugprone-suspicious-include)
#include <filesystem>
#include <iostream>

namespace {
std::vector<char> pcm;
std::uint64_t produced = 0;
bool consumer_failed = false;

void require(bool condition, const char* message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

OSStatus checked_produce(DRTrackRef track, DRTrackMessage message, void* parameter) {
    const auto result = oac::produce(track, message, parameter);
    if (message == kDRTrackMessageProduceData) {
        const auto& output = *static_cast<DRTrackProductionInfo*>(parameter);
        const auto* bytes = static_cast<char*>(output.buffer);
        consumer_failed |= result != noErr || output.actCount > output.reqCount ||
                           output.actCount % 2352 ||
                           !std::equal(bytes, bytes + output.actCount,
                               pcm.begin() + std::ptrdiff_t{225} * 2352 +
                                   static_cast<std::ptrdiff_t>(output.requestedAddress));
        produced += output.actCount;
    }
    return result;
}

void transfers(DRTrackRef track, DRTrackMessage message, UInt32 capacity) {
    const auto length = (message == kDRTrackMessageProduceData ? 300 : 225) * 2352u;
    const auto start = message == kDRTrackMessageProduceData ? 225 * 2352u : 0;
    std::vector<char> buffer(capacity + 32, 0x5a);
    UInt64 address = 0;
    while (address < length) {
        std::fill(buffer.begin(), buffer.end(), 0x5a);
        DRTrackProductionInfo output{buffer.data(), capacity, 0, 0, 2352, address};
        require(oac::produce(track, message, &output) == noErr, "Production rejected capacity");
        require(output.actCount > 0 && output.actCount <= capacity && output.actCount % 2352 == 0,
            "Production did not return whole sectors within capacity");
        require(std::equal(buffer.begin(), buffer.begin() + output.actCount,
                    pcm.begin() + start + static_cast<std::ptrdiff_t>(address)),
            "Produced audio differs from the requested PCM");
        require(std::all_of(buffer.begin() + output.actCount, buffer.end(),
                    [](char c) { return c == 0x5a; }),
            "Production wrote beyond the returned audio");
        address += output.actCount;
        require(bool(output.flags & kDRFlagNoMoreData) == (address == length),
            "Incorrect end-of-data flag");
    }
    DRTrackProductionInfo eof{buffer.data(), capacity, 1, 0, 2352, address};
    require(oac::produce(track, message, &eof) == noErr && eof.actCount == 0 &&
                (eof.flags & kDRFlagNoMoreData),
        "Incorrect EOF response");
}
}  // namespace

int main(int argc, char** argv) {
    try {
        require(argc == 2, "Pass a temporary PCM filename");
        const std::filesystem::path path(argv[1]);
        struct Cleanup {
            std::filesystem::path path;
            ~Cleanup() {
                oac::audio.clear();
                std::filesystem::remove(path);
            }
        } cleanup{path};
        pcm.resize(std::size_t{525} * 2352);
        for (std::size_t i = std::size_t{150} * 2352; i < pcm.size(); ++i) {
            pcm[i] = static_cast<char>((i * 13 + (i >> 8)) % 256);
        }
        {
            std::ofstream file(path, std::ios::binary);
            file.write(pcm.data(), static_cast<std::streamsize>(pcm.size()));
            require(bool(file), "Cannot create test PCM");
        }
        oac::Track track{};
        track.number = 1;
        track.start = -150;
        track.index_one = 75;
        track.end = 375;
        oac::Plan plan{};
        plan.pcm = path.string();
        plan.lead_out = 375;
        plan.tracks = {track};
        auto props = oac::properties();
        oac::set_number(props, kDRTrackLengthKey, 300);
        oac::set_number(props, kDRBlockSizeKey, kDRBlockSizeAudio);
        oac::set_number(props, kDRBlockTypeKey, kDRBlockTypeAudio);
        oac::set_number(props, kDRDataFormKey, kDRDataFormAudio);
        oac::set_number(props, kDRSessionFormatKey, kDRSessionFormatAudio);
        oac::set_number(props, kDRTrackModeKey, kDRTrackModeAudio);
        oac::CF<DRTrackRef> native(DRTrackCreate(props, checked_produce));
        oac::audio.emplace(native, std::make_unique<oac::Audio>(plan, track));

        for (auto capacity : {2352u, 2353u, 131072u, 1048576u}) {
            transfers(native, kDRTrackMessageProduceData, capacity);
            transfers(native, kDRTrackMessageProducePreGap, capacity);
        }
        for (auto capacity : {0u, 1u, 2351u}) {
            char buffer[2352]{};
            DRTrackProductionInfo output{buffer, capacity, 99, 0, 2352, 0};
            require(oac::produce(native, kDRTrackMessageProduceData, &output) != noErr &&
                        output.actCount == 0,
                "Insufficient capacity did not fail explicitly");
        }
        oac::audio.at(native)->error.clear();
        const auto speed = DRTrackSpeedTest(native, 5000, 300 * 2352);
        require(speed > 0 && produced >= std::uint64_t{300} * 2352 && !consumer_failed &&
                    oac::audio.at(native)->error.empty(),
            "DiscRecording's production cycle failed");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
