"""Setting definitions shared by native storage, imports and the settings editor."""

import math
from dataclasses import dataclass

type SettingValue = str | bool | int | float


@dataclass(frozen=True, slots=True)
class Field:
    default: SettingValue
    minimum: int | float | None = None
    maximum: int | float | None = None
    choices: tuple[str, ...] = ()
    # Account details belong to this installation: named profiles neither save
    # them nor replace them when loaded, so a shared profile carries no password.
    account: bool = False

    def validate(self, key: str, value: SettingValue) -> SettingValue:
        if type(value) is not type(self.default):
            raise ValueError(f"{key}: expected {type(self.default).__name__}")

        if isinstance(value, str):
            if len(value) > 8192 or "\0" in value:
                raise ValueError(
                    f"{key}: text is too long or contains a null character"
                )

            if self.choices and value not in self.choices:
                raise ValueError(f"{key}: unsupported choice")
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(value):
                raise ValueError(f"{key}: value must be finite")

            if self.minimum is not None and value < self.minimum:
                raise ValueError(f"{key}: below {self.minimum}")

            if self.maximum is not None and value > self.maximum:
                raise ValueError(f"{key}: above {self.maximum}")

        return value
