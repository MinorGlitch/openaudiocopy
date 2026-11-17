from collections.abc import Callable

class OpticalError(RuntimeError):
    code: int

class MacOSDrive:
    def __init__(self, registry_id: int) -> None: ...
    def acquire(
        self,
        expected_media_id: int,
        bsd_name: str,
        cancelled: Callable[[], bool],
    ) -> None: ...
    def command(
        self, cdb: bytes, capacity: int, timeout_ms: int
    ) -> tuple[int, int, int, int, bytes, bytes]: ...
    @property
    def media_unchanged(self) -> bool: ...
    @property
    def cleanup_error(self) -> str | None: ...
    def close(self) -> int | None: ...
