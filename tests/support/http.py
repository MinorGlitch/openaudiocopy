"""The one HTTP transport for tests: it records requests and answers from a script."""

from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import ResourceClient

type Answer = Response | Exception | Callable[[Request, CancellationToken], Response]


class ScriptedTransport[A: Answer]:
    """Answer every request without leaving the process, recording it first.

    The answer is a fixed response, an exception to raise as a transport
    failure, or a callable that simulates a service from the request.
    """

    def __init__(self, answer: A) -> None:
        self.answer = answer
        self.requests: list[Request] = []

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        answer = self.answer
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, Response):
            return answer
        return answer(request, cancel)

    def client(self, path: Path, cache: str = "responses.sqlite3") -> ResourceClient:
        return ResourceClient(self, ResponseCache(path / cache))
