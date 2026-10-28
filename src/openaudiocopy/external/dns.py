"""Bound OS name resolution without making request cancellation wait for it.

System getaddrinfo cannot be interrupted portably. At most four daemon workers
may remain in that OS call. Cancelled requests discard their answer, and later
requests fail explicitly while all slots are occupied. No executor shutdown can
join these workers and hold a Qt worker or process exit open.
"""

import asyncio
import socket
from concurrent.futures import Future, InvalidStateError
from contextlib import suppress
from threading import BoundedSemaphore, Thread

type AddressInfo = tuple[
    socket.AddressFamily,
    socket.SocketKind,
    int,
    str,
    tuple[int, bytes] | tuple[str, int] | tuple[str, int, int, int],
]


class Resolver:
    def __init__(self, limit: int = 4) -> None:
        self._slots = BoundedSemaphore(limit)

    async def lookup(
        self,
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int,
        kind: int,
        protocol: int,
        flags: int,
    ) -> list[AddressInfo]:
        if not self._slots.acquire(blocking=False):
            raise OSError("DNS resolution capacity exhausted; try again later")
        answer: Future[list[AddressInfo]] = Future()

        def resolve() -> None:
            try:
                addresses = socket.getaddrinfo(
                    host, port, family, kind, protocol, flags
                )
            except Exception as error:
                with suppress(InvalidStateError):
                    answer.set_exception(error)
            else:
                with suppress(InvalidStateError):
                    answer.set_result(addresses)
            finally:
                self._slots.release()

        try:
            Thread(target=resolve, name="openaudiocopy-dns", daemon=True).start()
        except RuntimeError:
            self._slots.release()
            raise
        return await asyncio.wrap_future(answer)


_resolver = Resolver()


class HttpEventLoop(asyncio.EventLoop):
    """Keep the platform's native socket loop; only DNS scheduling differs."""

    async def getaddrinfo(
        self,
        host: str | bytes | None,
        port: str | bytes | int | None,
        *,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[AddressInfo]:
        return await _resolver.lookup(host, port, family, type, proto, flags)
