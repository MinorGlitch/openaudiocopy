// No recorder access: exercise the COM containers returned by IMAPI.
#include "windows_common.hpp"
#include <limits>

void require(bool condition) {
    if (!condition) throw std::runtime_error("Windows capability regression");
}
SAFEARRAY* values(VARTYPE container, VARTYPE element, ULONG number) {
    SAFEARRAYBOUND bound{1, 3};
    SAFEARRAY* result = SafeArrayCreate(container, 1, &bound);
    if (!result) throw std::bad_alloc();
    LONG index = 3;
    if (container == VT_VARIANT) {
        VARIANT item;
        VariantInit(&item);
        item.vt = element;
        item.ulVal = number;
        oac::checked(SafeArrayPutElement(result, &index, &item), "Constructing test variant");
    } else {
        oac::checked(SafeArrayPutElement(result, &index, &number), "Constructing test number");
    }
    return result;
}
int main() {
    BYTE disc[34]{};
    disc[1] = 32;
    disc[21] = 79; disc[22] = 59; disc[23] = 74;
    require(oac::disc_capacity(disc, sizeof(disc)) == 359849);
    for (int fault = 0; fault < 3; ++fault) {
        disc[1] = fault == 0 ? 40 : 32;
        disc[22] = fault == 1 ? 60 : 59;
        bool rejected = false;
        try { oac::disc_capacity(disc, fault == 2 ? 23 : sizeof(disc)); }
        catch (const std::runtime_error&) { rejected = true; }
        require(rejected);
    }
    // Disc status and type as Display CD-R Information shows them.
    disc[1] = 32;
    disc[22] = 59;
    require(oac::disc_details(disc, sizeof(disc))["status"] == "empty");
    require(oac::disc_details(disc, sizeof(disc))["used"] == 0);
    require(oac::disc_details(disc, sizeof(disc))["disc_type"] == "CD-DA or CD-ROM");
    disc[2] = 0x0e;
    disc[8] = 0x20;
    require(oac::disc_details(disc, sizeof(disc))["status"] == "finished");
    require(oac::disc_details(disc, sizeof(disc))["used"].is_null());
    require(oac::disc_details(disc, sizeof(disc))["disc_type"] == "CD-ROM XA");
    disc[2] = 0x01;
    disc[8] = 0xff;
    require(oac::disc_details(disc, sizeof(disc))["status"] == "open");
    require(oac::disc_details(disc, sizeof(disc))["disc_type"].is_null());
    // The ATIP lead-in, as the manufacturer is named from it.
    BYTE atip[28]{};
    atip[1] = 26;
    atip[8] = 97; atip[9] = 24; atip[10] = 1;
    require(oac::atip_lead_in(atip, sizeof(atip)) == "97:24:01");
    atip[8] = 0;
    require(oac::atip_lead_in(atip, sizeof(atip)).is_null());
    require(oac::atip_lead_in(atip, 11).is_null());
    for (auto type : {VT_I4, VT_UI4}) {
        require(oac::numbers(values(type, type, 705)) == std::vector<LONG>{705});
        require(oac::numbers(values(VT_VARIANT, type, 3)) == std::vector<LONG>{3});
    }
    for (auto container : {VT_UI4, VT_VARIANT}) {
        bool rejected = false;
        try { oac::numbers(values(container, VT_UI4, std::numeric_limits<ULONG>::max())); }
        catch (const std::runtime_error&) { rejected = true; }
        require(rejected);
    }
    bool rejected = false;
    try { oac::numbers(values(VT_VARIANT, VT_BOOL, 1)); }
    catch (const std::runtime_error&) { rejected = true; }
    require(rejected);
    return 0;
}
