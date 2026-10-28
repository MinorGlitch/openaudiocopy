"""Resource limits for native parser workers, applied before opening an input."""

import sys

MAX_INPUT_BYTES = 256 * 1024 * 1024
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_LINE_BYTES = 48 * 1024 * 1024
MAX_ROWS = 50_000
MAX_LOB_BYTES = 32 * 1024 * 1024
MAX_WORKER_SECONDS = 120
MAX_WORKER_MEMORY = 2 * 1024 * 1024 * 1024


def apply_worker_limits() -> object | None:
    if sys.platform == "win32":
        return _windows_job()
    else:
        import resource

        resource.setrlimit(
            resource.RLIMIT_CPU, (MAX_WORKER_SECONDS, MAX_WORKER_SECONDS)
        )
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        if sys.platform != "darwin":
            resource.setrlimit(
                resource.RLIMIT_AS, (MAX_WORKER_MEMORY, MAX_WORKER_MEMORY)
            )

        # macOS rejects RLIMIT_AS/RLIMIT_DATA changes. The parent monitors RSS there.
        return None


def _windows_job() -> object:
    # The child assigns itself before loading the native parser. The handle must
    # remain live until process exit. Failure aborts import rather than weakening it.
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("minimum_working_set", ctypes.c_size_t),
            ("maximum_working_set", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "read_operations",
                "write_operations",
                "other_operations",
                "read_bytes",
                "write_bytes",
                "other_bytes",
            )
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io", IoCounters),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    # This branch runs only on Windows; macOS type stubs omit WinDLL.
    # pyrefly: ignore [missing-attribute]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]

    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE

    handle = kernel.CreateJobObjectW(None, None)

    limits = ExtendedLimits()
    # Per-process memory, active process count, process CPU time and kill on close.
    limits.basic.flags = 0x100 | 0x8 | 0x2 | 0x2000
    limits.basic.active_processes = 1
    limits.basic.process_time = MAX_WORKER_SECONDS * 10_000_000
    limits.process_memory = MAX_WORKER_MEMORY

    if (
        not handle
        or not kernel.SetInformationJobObject(
            handle,
            9,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        )
        or not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess())
    ):
        raise OSError("Cannot apply import worker resource limits")

    return handle
