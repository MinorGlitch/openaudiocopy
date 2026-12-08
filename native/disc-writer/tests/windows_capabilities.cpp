// No recorder access: exercise the COM containers returned by IMAPI.
#include "windows_common.hpp"
#include <limits>

void require(bool condition) {
    if (!condition) {
        throw std::runtime_error("Windows capability regression");
    }
}
SAFEARRAY* values(VARTYPE container, VARTYPE element, ULONG number) {
    SAFEARRAYBOUND bound{1, 3};
    SAFEARRAY* result = SafeArrayCreate(container, 1, &bound);
    if (!result) {
        throw std::bad_alloc();
    }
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
    for (VARTYPE type : {VARTYPE{VT_I4}, VARTYPE{VT_UI4}}) {
        require(oac::numbers(values(type, type, 705)) == std::vector<LONG>{705});
        require(oac::numbers(values(VT_VARIANT, type, 3)) == std::vector<LONG>{3});
    }
    for (VARTYPE container : {VARTYPE{VT_UI4}, VARTYPE{VT_VARIANT}}) {
        bool rejected = false;
        try {
            oac::numbers(values(container, VT_UI4, std::numeric_limits<ULONG>::max()));
        } catch (const std::runtime_error&) {
            rejected = true;
        }
        require(rejected);
    }
    bool rejected = false;
    try {
        oac::numbers(values(VT_VARIANT, VT_BOOL, 1));
    } catch (const std::runtime_error&) {
        rejected = true;
    }
    require(rejected);

    // IMAPI reports a drive's refusal as success with sense data: illegal
    // request, logical block address out of range.
    const BYTE sense[18] = {0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x21, 0};
    bool refused = false;
    try {
        oac::command_checked(S_IMAPI_COMMAND_HAS_SENSE_DATA, sense, "Writing");
    } catch (const oac::mmc::CommandError& error) {
        refused = error.sense.key == 5 && error.sense.code == 0x21;
    }
    require(refused);
    oac::command_checked(S_OK, sense, "Writing");
    bool failed = false;
    try {
        oac::command_checked(E_FAIL, sense, "Writing");
    } catch (const oac::mmc::CommandError&) {
    } catch (const std::runtime_error&) {
        failed = true;
    }
    require(failed);
    return 0;
}
