#pragma once
// libburn on Linux: recorder discovery, the disc's description, erasing,
// Test CD-R Capacity, and session-at-once writing of a first session.
#include "writer.hpp"

namespace oac::libburn {
// libburn is initialized for one request and finished afterwards.
class Library {
public:
    Library();
    ~Library();
    Library(const Library&) = delete;
    Library& operator=(const Library&) = delete;
};

Json discover();

// What libburn reports about the recorder and disc, without the session facts
// the MMC layer reads: kind, blank, erasable, capacity, speeds, the
// session-at-once capabilities, the CD Mastering flags (as "mastering") and
// the recorded sectors (as "used").
Json inspect(const std::string& path);

void validate(const Plan& plan);
// Offline format probe: the CD-Text packs libburn would write to the lead-in.
Json text_packs(const Plan& plan);

// Writes a first session at once. `generation` is the insertion the request
// was approved for.
void write(const std::string& path, const std::string& generation, const Json& request,
           const Plan& plan);
Json capacity(const std::string& path, const std::string& generation, const Json& request);
void erase(const std::string& path, bool quick);
} // namespace oac::libburn
