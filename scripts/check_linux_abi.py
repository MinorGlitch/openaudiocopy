"""Compare SG_IO and CD-ROM request layouts with the installed Linux UAPI headers."""

import ctypes
import subprocess
import sys
import tempfile
from pathlib import Path

from openaudiocopy.devices.hardware.linux.native import (
    DRIVE_STATUS,
    GET_DISK_SEQUENCE,
    SG_IO,
    TIMED_MEDIA_CHANGE,
    SgRequest,
)

SOURCE = r"""
#include <stddef.h>
#include <stdio.h>
#include <linux/cdrom.h>
#include <linux/fs.h>
#include <sys/ioctl.h>
#include <scsi/sg.h>
int main(void) {
    printf("%zu %zu %zu %zu %zu %zu %zu %zu %zu %lu %lu %lu %lu\n",
        sizeof(sg_io_hdr_t), offsetof(sg_io_hdr_t, dxferp),
        offsetof(sg_io_hdr_t, cmdp), offsetof(sg_io_hdr_t, sbp),
        offsetof(sg_io_hdr_t, timeout), offsetof(sg_io_hdr_t, usr_ptr),
        offsetof(sg_io_hdr_t, status), offsetof(sg_io_hdr_t, resid),
        sizeof(struct cdrom_timed_media_change_info),
        (unsigned long)SG_IO, (unsigned long)CDROM_DRIVE_STATUS,
        (unsigned long)CDROM_TIMED_MEDIA_CHANGE, (unsigned long)BLKGETDISKSEQ);
    return 0;
}
"""


def main() -> None:
    if sys.platform != "linux":
        raise SystemExit("This ABI check requires Linux UAPI headers and a C compiler")

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-abi-") as temporary:
        folder = Path(temporary)
        source, executable = folder / "abi.c", folder / "abi"
        source.write_text(SOURCE)
        subprocess.run(["cc", str(source), "-o", str(executable)], check=True)
        native = tuple(
            map(int, subprocess.check_output([str(executable)], text=True).split())
        )

    expected = (
        ctypes.sizeof(SgRequest),
        SgRequest.data.offset,
        SgRequest.command.offset,
        SgRequest.sense.offset,
        SgRequest.timeout.offset,
        SgRequest.user_pointer.offset,
        SgRequest.status.offset,
        SgRequest.residual.offset,
        16,
        SG_IO,
        DRIVE_STATUS,
        TIMED_MEDIA_CHANGE,
        GET_DISK_SEQUENCE,
    )
    if native != expected:
        raise RuntimeError(f"Linux ABI mismatch: headers {native}, adapter {expected}")
    print("Linux SG_IO and media ioctl layouts match the installed headers.")


if __name__ == "__main__":
    main()
