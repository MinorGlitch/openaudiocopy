#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

namespace oac::optical {

class OpticalError : public std::runtime_error {
public:
    std::uint32_t code;
    OpticalError(std::uint32_t value, const std::string& message)
        : std::runtime_error(message), code(value) {}
};

struct Reply {
    std::uint32_t io_return{};
    std::uint32_t service_response{};
    std::uint32_t task_status{};
    std::uint64_t transferred{};
    std::vector<std::uint8_t> sense;
    std::vector<std::uint8_t> data;
    bool good() const;
    bool media_changed() const;
};

using Cancelled = std::function<bool()>;

class MacOSDrive {
public:
    explicit MacOSDrive(std::uint64_t registry_id);
    ~MacOSDrive() noexcept;
    MacOSDrive(const MacOSDrive&) = delete;
    MacOSDrive& operator=(const MacOSDrive&) = delete;

    void acquire(std::uint64_t expected_media_id, const std::string& bsd_name,
                 const Cancelled& cancelled);
    Reply command(std::span<const std::uint8_t> cdb, std::size_t capacity,
                  std::uint32_t timeout_ms);
    bool media_unchanged() const;
    std::optional<std::string> cleanup_error() const;
    std::optional<std::uint64_t> close();

private:
    struct State;
    std::unique_ptr<State> state_;
};

}  // namespace oac::optical
