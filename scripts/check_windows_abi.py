"""Compare ctypes with the Windows SDK from an MSVC development environment."""

import ctypes
import subprocess
import sys
import tempfile
from pathlib import Path

from openaudiocopy.devices.hardware.windows.abi import (
    CD_RAW_READ_SUBCODE_SIZE,
    CD_RAW_SECTOR_WITH_C2_SIZE,
    CD_RAW_SECTOR_WITH_SUBCODE_SIZE,
    CDDA,
    CHECK_VERIFY,
    QUERY_PROPERTY,
    RAW_READ,
    RAW_WITH_C2,
    RAW_WITH_SUBCODE,
    READ_TOC_EX,
    DeviceInfoData,
    DeviceInterfaceData,
    Guid,
    PropertyKey,
    RawReadInfo,
)
from openaudiocopy.devices.hardware.windows.position import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)
from openaudiocopy.encoding.windows_job import _BasicLimits, _ExtendedLimits

SOURCE = r"""
#include <windows.h>
#include <setupapi.h>
#include <ntddcdrm.h>
#include <ntddstor.h>
#include <ntddscsi.h>
#include <devpropdef.h>
#include <cfgmgr32.h>
#include <stddef.h>
#include <stdio.h>
int main(void) {
    CDROM_READ_TOC_EX toc = {0};
    toc.Format = CDROM_READ_TOC_EX_FORMAT_FULL_TOC;
    toc.Msf = 1;
    printf("%zu %zu %zu %zu %zu %zu %zu %zu %zu %zu %zu %zu "
        "%lu %lu %lu %lu %u %zu %zu %zu %zu %zu %zu %zu %zu "
        "%d %d %d %d %d %d %zu %zu %zu %zu\n",
        sizeof(GUID), __alignof(GUID), sizeof(SP_DEVICE_INTERFACE_DATA),
        offsetof(SP_DEVICE_INTERFACE_DATA, Reserved), sizeof(SP_DEVINFO_DATA),
        offsetof(SP_DEVINFO_DATA, Reserved), sizeof(DEVPROPKEY),
        sizeof(RAW_READ_INFO), offsetof(RAW_READ_INFO, SectorCount),
        offsetof(RAW_READ_INFO, TrackMode), sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W),
        offsetof(SP_DEVICE_INTERFACE_DETAIL_DATA_W, DevicePath),
        (unsigned long)IOCTL_CDROM_RAW_READ, (unsigned long)IOCTL_CDROM_READ_TOC_EX,
        (unsigned long)IOCTL_STORAGE_CHECK_VERIFY2,
        (unsigned long)IOCTL_STORAGE_QUERY_PROPERTY,
        (unsigned int)*((unsigned char *)&toc), sizeof(STORAGE_PROPERTY_QUERY),
        offsetof(STORAGE_ADAPTER_DESCRIPTOR, MaximumTransferLength),
        offsetof(STORAGE_ADAPTER_DESCRIPTOR, AlignmentMask),
        offsetof(STORAGE_DEVICE_DESCRIPTOR, VendorIdOffset),
        offsetof(STORAGE_DEVICE_DESCRIPTOR, ProductIdOffset),
        offsetof(STORAGE_DEVICE_DESCRIPTOR, ProductRevisionOffset),
        offsetof(STORAGE_DEVICE_DESCRIPTOR, BusType),
        offsetof(STORAGE_DEVICE_DESCRIPTOR, RawDeviceProperties),
        (int)RawWithC2, (int)CD_RAW_SECTOR_WITH_C2_SIZE,
        (int)CDDA, (int)RawWithSubCode,
        (int)CD_RAW_READ_SUBCODE_SIZE, (int)CD_RAW_SECTOR_WITH_SUBCODE_SIZE,
        sizeof(JOBOBJECT_BASIC_LIMIT_INFORMATION),
        offsetof(JOBOBJECT_BASIC_LIMIT_INFORMATION, LimitFlags),
        sizeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION),
        offsetof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION, ProcessMemoryLimit));
    printf("%zu %zu %zu %zu %zu %zu %zu %zu %zu %lu\n",
        sizeof(SCSI_PASS_THROUGH), __alignof(SCSI_PASS_THROUGH),
        offsetof(SCSI_PASS_THROUGH, ScsiStatus),
        offsetof(SCSI_PASS_THROUGH, DataIn),
        offsetof(SCSI_PASS_THROUGH, DataTransferLength),
        offsetof(SCSI_PASS_THROUGH, TimeOutValue),
        offsetof(SCSI_PASS_THROUGH, DataBufferOffset),
        offsetof(SCSI_PASS_THROUGH, SenseInfoOffset),
        offsetof(SCSI_PASS_THROUGH, Cdb),
        (unsigned long)IOCTL_SCSI_PASS_THROUGH);
    printf("%zu %zu %zu %lu %lu %lu %lu %lu\n",
        sizeof(CONFIGRET), sizeof(DEVINST), sizeof(DEVPROPTYPE),
        (unsigned long)CM_LOCATE_DEVNODE_NORMAL,
        (unsigned long)CR_INVALID_DEVNODE, (unsigned long)CR_NO_SUCH_DEVNODE,
        (unsigned long)CR_DEVICE_NOT_THERE, (unsigned long)DEVPROP_TYPE_FILETIME);
    return 0;
}
"""


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("This ABI check requires Windows, the Windows SDK and MSVC")

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-abi-") as temporary:
        folder = Path(temporary)
        source, executable = folder / "abi.c", folder / "abi.exe"
        source.write_text(SOURCE)
        subprocess.run(
            ["cl", "/nologo", str(source), f"/Fe:{executable}"],
            cwd=folder,
            check=True,
        )
        native = tuple(
            map(int, subprocess.check_output([str(executable)], text=True).split())
        )

    expected = (
        ctypes.sizeof(Guid),
        ctypes.alignment(Guid),
        ctypes.sizeof(DeviceInterfaceData),
        DeviceInterfaceData.reserved.offset,
        ctypes.sizeof(DeviceInfoData),
        DeviceInfoData.reserved.offset,
        ctypes.sizeof(PropertyKey),
        ctypes.sizeof(RawReadInfo),
        RawReadInfo.sector_count.offset,
        RawReadInfo.track_mode.offset,
        8,
        4,
        RAW_READ,
        READ_TOC_EX,
        CHECK_VERIFY,
        QUERY_PROPERTY,
        0x82,
        12,
        8,
        16,
        12,
        16,
        20,
        28,
        36,
        RAW_WITH_C2,
        CD_RAW_SECTOR_WITH_C2_SIZE,
        CDDA,
        RAW_WITH_SUBCODE,
        CD_RAW_READ_SUBCODE_SIZE,
        CD_RAW_SECTOR_WITH_SUBCODE_SIZE,
        ctypes.sizeof(_BasicLimits),
        _BasicLimits.flags.offset,
        ctypes.sizeof(_ExtendedLimits),
        _ExtendedLimits.process_memory.offset,
        ctypes.sizeof(ScsiPassThrough),
        ctypes.alignment(ScsiPassThrough),
        ScsiPassThrough.status.offset,
        ScsiPassThrough.direction.offset,
        ScsiPassThrough.data_length.offset,
        ScsiPassThrough.timeout.offset,
        ScsiPassThrough.data_offset.offset,
        ScsiPassThrough.sense_offset.offset,
        ScsiPassThrough.command.offset,
        SCSI_PASS_THROUGH,
        4,
        4,
        4,
        0,
        0x05,
        0x0D,
        0x24,
        0x10,
    )
    if native != expected:
        raise RuntimeError(
            f"Windows SDK ABI mismatch: SDK {native}, adapter {expected}"
        )
    print("Windows CD-ROM, storage and SetupAPI layouts match the installed SDK.")


if __name__ == "__main__":
    main()
