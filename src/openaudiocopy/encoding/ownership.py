"""One OS-held lease per queue; process death releases it without PID heuristics."""

import os
from pathlib import Path


class QueueLease:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = path.open("a+b")
        path.chmod(0o600)
        try:
            if os.name == "nt":
                import msvcrt

                self._stream.seek(0)
                if not self._stream.read(1):
                    self._stream.write(b"0")
                    self._stream.flush()
                self._stream.seek(0)
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self._stream.close()
            raise OSError(
                "This encoding queue is already open in another instance"
            ) from error

    def close(self) -> None:
        self._stream.close()
