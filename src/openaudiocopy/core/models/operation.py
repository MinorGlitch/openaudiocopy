"""Reading passes are independent of output format and encoder selection."""

from enum import StrEnum


class ReadPass(StrEnum):
    TEST = "Test"
    COPY = "Copy"


class ExtractionOperation(StrEnum):
    COPY = "Copy"
    TEST = "Test"
    TEST_COPY = "Test & Copy"

    @property
    def passes(self) -> tuple[ReadPass, ...]:
        if self == self.TEST_COPY:
            return (ReadPass.TEST, ReadPass.COPY)
        if self == self.TEST:
            return (ReadPass.TEST,)
        return (ReadPass.COPY,)

    @property
    def writes_audio(self) -> bool:
        return self != self.TEST
