// No recorder access: the MMC replies and parameters every platform shares.
#include "mmc.hpp"
#include <cstdio>

namespace {
void require(bool condition, const char* what) {
    if (!condition) {
        throw std::runtime_error(std::string("MMC contract: ") + what);
    }
}

template <typename Function>
bool refused(Function function) {
    try {
        function();
    } catch (const std::runtime_error&) {
        return true;
    }
    return false;
}

void disc_information() {
    using oac::mmc::DiscInformation;
    std::uint8_t disc[34]{};
    disc[1] = 32;
    disc[4] = 1;
    disc[5] = 1;
    disc[6] = 1;
    disc[17] = 97;
    disc[18] = 26;
    disc[19] = 66;
    disc[21] = 79;
    disc[22] = 59;
    disc[23] = 74;
    auto blank = oac::mmc::parse_disc_information(disc, sizeof(disc));
    require(blank.status == DiscInformation::Status::empty, "blank status");
    require(blank.next_lead_in == -11634, "first lead-in");
    require(blank.last_lead_out == 359849, "capacity");
    require(blank.sessions == 0 && blank.next_track == 1, "blank sessions");

    // A disc left open after one session of six tracks: the drive counts the
    // empty session it has room for, numbered for the next track.
    disc[2] = 0x01;
    disc[4] = 2;
    disc[5] = 7;
    disc[6] = 7;
    disc[17] = 22;
    disc[18] = 32;
    disc[19] = 0;
    auto open = oac::mmc::parse_disc_information(disc, sizeof(disc));
    require(open.status == DiscInformation::Status::open, "open status");
    require(open.sessions == 1 && open.next_track == 7, "open sessions");
    require(open.next_lead_in == (22 * 60 + 32) * 75 - 150, "next lead-in");
    auto details = oac::mmc::disc_details(open);
    require(details["status"] == "open" && details["last_track"] == 6, "open details");
    require(details["next_lead_in"] == open.next_lead_in, "open details lead-in");

    // An interrupted first session: incomplete, with no room for another.
    disc[2] = 0x05;
    disc[4] = 1;
    disc[5] = 1;
    disc[6] = 1;
    disc[17] = 97;
    disc[18] = 26;
    disc[19] = 66;
    auto interrupted = oac::mmc::parse_disc_information(disc, sizeof(disc));
    require(interrupted.session_incomplete && interrupted.sessions == 0, "incomplete");
    details = oac::mmc::disc_details(interrupted);
    require(details["status"] == "open" && details["next_lead_in"].is_null(), "incomplete details");

    disc[2] = 0x0e;
    disc[8] = 0x20;
    details = oac::mmc::disc_details(oac::mmc::parse_disc_information(disc, sizeof(disc)));
    require(details["status"] == "finished" && details["used"].is_null(), "finished");
    require(details["disc_type"] == "CD-ROM XA", "disc type");

    disc[1] = 40;
    require(refused([&] { oac::mmc::parse_disc_information(disc, sizeof(disc)); }), "length");
    disc[1] = 32;
    require(refused([&] { oac::mmc::parse_disc_information(disc, 23); }), "short reply");
    disc[22] = 60;
    require(refused([&] { oac::mmc::parse_disc_information(disc, sizeof(disc)); }), "seconds");
}

void atip() {
    std::uint8_t reply[28]{};
    reply[1] = 26;
    reply[4] = 0xd5;
    reply[8] = 97;
    reply[9] = 24;
    reply[10] = 1;
    reply[12] = 79;
    reply[13] = 59;
    reply[14] = 74;
    const auto parsed = oac::mmc::parse_atip(reply, sizeof(reply));
    if (!parsed) {
        require(false, "ATIP parsed");
        return;
    }
    const auto& atip = *parsed;
    require(oac::mmc::msf_text(atip.lead_in) == "97:24:01", "ATIP lead-in");
    require(atip.last_lead_out == 359849 && atip.writing_power == 0xd5, "ATIP facts");
    reply[8] = 0;
    require(!oac::mmc::parse_atip(reply, sizeof(reply)), "pressed disc");
    require(!oac::mmc::parse_atip(reply, 11), "short ATIP");
}

void sense_and_parameters() {
    std::uint8_t fixed[18]{0x70, 0, 0x02, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x04, 0x08};
    auto busy = oac::mmc::parse_sense(fixed, sizeof(fixed));
    require(busy.busy() && busy.text().rfind("[2 04 08] Not ready", 0) == 0, "busy sense");

    oac::mmc::Bytes current(52);
    current[0] = 0x85;
    current[1] = 50;
    auto page = oac::mmc::raw_write_parameters(current, true, true);
    require(page[0] == 0x05 && page[2] == 0x53 && page[3] == 0xc0 && page[4] == 0x03, "raw page");
    page = oac::mmc::raw_write_parameters(current, false, false);
    require(page[2] == 0x43 && page[3] == 0x00, "closing raw page");
    require(oac::mmc::parse_mastering(0x3d).raw_multisession, "raw multi-session");
}
}  // namespace

int main() {
    try {
        disc_information();
        atip();
        sense_and_parameters();
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
    return 0;
}
