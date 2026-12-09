"""Windows SDK structures with fixed-width fields, also testable on Unix hosts."""

import ctypes
import uuid


class Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, value: str) -> Guid:
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class DeviceInterfaceData(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32),
        ("guid", Guid),
        ("flags", ctypes.c_uint32),
        ("reserved", ctypes.c_void_p),
    ]


class DeviceInfoData(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32),
        ("guid", Guid),
        ("instance", ctypes.c_uint32),
        ("reserved", ctypes.c_void_p),
    ]


class PropertyKey(ctypes.Structure):
    _fields_ = [("guid", Guid), ("pid", ctypes.c_uint32)]


class RawReadInfo(ctypes.Structure):
    _fields_ = [
        ("disk_offset", ctypes.c_int64),
        ("sector_count", ctypes.c_uint32),
        ("track_mode", ctypes.c_int32),
    ]


CDROM_INTERFACE = Guid.parse("53f56308-b6bf-11d0-94f2-00a0c91efb8b")
LAST_ARRIVAL = PropertyKey(Guid.parse("83da6326-97a6-4088-9453-a1923f573b29"), 102)
READ_TOC_EX = 0x24054
READ_Q_CHANNEL = 0x2402C
RAW_READ = 0x2403E
CDDA = 2
RAW_WITH_C2 = 4
RAW_WITH_SUBCODE = 5
CD_RAW_READ_SUBCODE_SIZE = 96
CD_RAW_SECTOR_WITH_C2_SIZE = 2648
CD_RAW_SECTOR_WITH_SUBCODE_SIZE = 2448
# IOCTL_STORAGE_CHECK_VERIFY, FILE_READ_ACCESS. The CD-ROM class driver answers
# its VERIFY2 variant without the media-change count, so a read handle is used.
CHECK_VERIFY = 0x2D4800
QUERY_PROPERTY = 0x2D1400
INVALID_HANDLE = ctypes.c_void_p(-1).value
