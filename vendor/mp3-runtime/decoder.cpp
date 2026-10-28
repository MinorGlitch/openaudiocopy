// A process boundary around mpg123. No audio device, resampling or gain adjustment.
#include <mpg123.h>
#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <limits>
#include <stdexcept>
#include <string>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static int decode(const std::filesystem::path& path, long long start, long long count) {
    if (start < 0 || count < 0 || count > std::numeric_limits<long long>::max() - start)
        throw std::runtime_error("Invalid PCM interval");
    if (mpg123_init() != MPG123_OK) throw std::runtime_error("Decoder initialization failed");
    int error = 0;
    auto* decoder = mpg123_new(nullptr, &error);
    if (!decoder) throw std::runtime_error("Decoder allocation failed");
    FILE* file = nullptr;
    try {
#ifdef _WIN32
        file = _wfopen(path.c_str(), L"rb");
        _setmode(_fileno(stdout), _O_BINARY);
        const int fd = file ? _fileno(file) : -1;
#else
        file = std::fopen(path.c_str(), "rb");
        const int fd = file ? fileno(file) : -1;
#endif
        if (!file) throw std::runtime_error("Cannot open MP3 input");
        const auto checked = [decoder](int status) {
            if (status != MPG123_OK) throw std::runtime_error(mpg123_strerror(decoder));
        };
        checked(mpg123_param(decoder, MPG123_ADD_FLAGS,
            MPG123_GAPLESS | MPG123_NO_RESYNC | MPG123_QUIET, 0));
        checked(mpg123_param(decoder, MPG123_REMOVE_FLAGS,
            MPG123_AUTO_RESAMPLE | MPG123_FUZZY, 0));
        checked(mpg123_param(decoder, MPG123_RVA, MPG123_RVA_OFF, 0));
        checked(mpg123_format_none(decoder));
        checked(mpg123_format(decoder, 44100, MPG123_STEREO, MPG123_ENC_SIGNED_16));
        if (mpg123_open_fd(decoder, fd) != MPG123_OK) throw std::runtime_error(mpg123_strerror(decoder));
        long rate = 0;
        int channels = 0, encoding = 0;
        if (mpg123_getformat(decoder, &rate, &channels, &encoding) != MPG123_OK ||
            rate != 44100 || channels != 2 || encoding != MPG123_ENC_SIGNED_16)
            throw std::runtime_error("MP3 must decode to stereo 44.1 kHz signed 16-bit PCM");
        // Recreate the same reservoir and synthesis history as a full decode.
        // Seeking with preframes restores most audio, but can still change PCM
        // rounding. Reading/discarding the prefix preserves exact addressed PCM.
        if (mpg123_seek64(decoder, 0, SEEK_SET) != 0)
            throw std::runtime_error("MP3 rewind failed");
        std::array<unsigned char, 32768> buffer{};
        long long received = 0;
        const long long end = start + count;
        while (received < end) {
            size_t done = 0;
            const auto wanted = static_cast<size_t>(std::min<long long>(end - received, buffer.size()/4)) * 4;
            const int status = mpg123_read(decoder, buffer.data(), wanted, &done);
            if (status != MPG123_OK && status != MPG123_DONE) throw std::runtime_error(mpg123_strerror(decoder));
            if (done % 4) throw std::runtime_error("Decoder returned a partial PCM frame");
            const unsigned short byte_order = 1;
            if (!*reinterpret_cast<const unsigned char*>(&byte_order)) {
                for (size_t i = 0; i < done; i += 2) std::swap(buffer[i], buffer[i+1]);
            }
            const auto skip = static_cast<size_t>(std::min<long long>(
                std::max<long long>(0, start - received), done/4)) * 4;
            if (done > skip && std::fwrite(buffer.data() + skip, 1, done - skip, stdout) != done - skip)
                throw std::runtime_error("PCM output failed");
            received += done/4;
            if (status == MPG123_DONE || !done) break;
        }
        if (received != end) throw std::runtime_error("Decoded MP3 is shorter than requested");
        if (std::fflush(stdout) != 0) throw std::runtime_error("PCM output failed");
        mpg123_delete(decoder);
        std::fclose(file);
        mpg123_exit();
        return 0;
    } catch (...) {
        mpg123_delete(decoder);
        if (file) std::fclose(file);
        mpg123_exit();
        throw;
    }
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        if (argc != 4) throw std::runtime_error("Usage: oac-mp3-decode FILE START COUNT");
        return decode(std::filesystem::path(argv[1]), std::stoll(argv[2]), std::stoll(argv[3]));
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
}
