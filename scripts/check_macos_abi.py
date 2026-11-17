"""Compare Darwin request layouts with the installed SDK, without accessing a drive."""

import ctypes
import subprocess
import sys
import tempfile
from pathlib import Path

from openaudiocopy.devices.hardware.macos.ioctl import (
    FULL_SECTOR_AREA,
    READ_CD,
    READ_TOC,
    SUBCHANNEL_AREA,
    UNKNOWN_SECTOR_TYPE,
    ReadRequest,
    TocRequest,
)

SOURCE = r"""
#include <stddef.h>
#include <stdio.h>
#include <IOKit/storage/IOCDMediaBSDClient.h>
#include <IOKit/storage/IOCDTypes.h>
#include <IOKit/IOKitLib.h>
int main(void) {
    printf("%zu %zu %zu %lu %zu %zu %zu %lu\n",
        sizeof(dk_cd_read_t), offsetof(dk_cd_read_t, bufferLength),
        offsetof(dk_cd_read_t, buffer), (unsigned long)DKIOCCDREAD,
        sizeof(dk_cd_read_toc_t), offsetof(dk_cd_read_toc_t, bufferLength),
        offsetof(dk_cd_read_toc_t, buffer), (unsigned long)DKIOCCDREADTOC);
    printf("%zu %zu %zu %u %u %u\n",
        offsetof(dk_cd_read_t, offset), offsetof(dk_cd_read_t, sectorArea),
        offsetof(dk_cd_read_t, sectorType),
        (unsigned)kCDSectorAreaSubChannel, (unsigned)kCDSectorTypeUnknown,
        (unsigned)(kCDSectorAreaSync | kCDSectorAreaHeader |
            kCDSectorAreaSubHeader | kCDSectorAreaUser | kCDSectorAreaAuxiliary));
    printf("%zu %zu %zu %zu %zu %zu\n",
        sizeof(io_registry_entry_t), sizeof(io_service_t), sizeof(mach_port_t),
        sizeof(kern_return_t), sizeof(uint64_t), sizeof(CFMutableDictionaryRef));
    return 0;
}
"""


def main() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This SDK check requires macOS with Command Line Tools")

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-abi-") as temporary:
        folder = Path(temporary)
        source, executable = folder / "abi.c", folder / "abi"
        source.write_text(SOURCE)
        subprocess.run(
            ["xcrun", "clang", str(source), "-o", str(executable)], check=True
        )
        native = tuple(
            map(int, subprocess.check_output([str(executable)], text=True).split())
        )

    expected = (
        ctypes.sizeof(ReadRequest),
        ReadRequest.buffer_length.offset,
        ReadRequest.buffer.offset,
        READ_CD,
        ctypes.sizeof(TocRequest),
        TocRequest.buffer_length.offset,
        TocRequest.buffer.offset,
        READ_TOC,
        ReadRequest.offset.offset,
        ReadRequest.sector_area.offset,
        ReadRequest.sector_type.offset,
        SUBCHANNEL_AREA,
        UNKNOWN_SECTOR_TYPE,
        FULL_SECTOR_AREA,
        4,
        4,
        4,
        4,
        8,
        ctypes.sizeof(ctypes.c_void_p),
    )
    if native != expected:
        raise RuntimeError(f"Darwin SDK ABI mismatch: SDK {native}, adapter {expected}")

    print(
        "Darwin read/TOC sizes, field offsets, ioctl numbers and subchannel selectors "
        "match the installed SDK."
    )


if __name__ == "__main__":
    main()
