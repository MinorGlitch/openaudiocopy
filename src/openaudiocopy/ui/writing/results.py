"""Present physical writing separately from verification and completion issues."""

from dataclasses import dataclass

from openaudiocopy.application.writing.service import WriteResult


@dataclass(frozen=True)
class WriteMessage:
    heading: str
    detail: str = ""
    warning: bool = False


def write_message(result: WriteResult) -> WriteMessage:
    if result.written:
        verification = result.verification_status
        if verification not in ("Matched", "Not requested"):
            heading = {
                "Mismatched": "Disc written; read-back did not match",
                "Incomplete": "Disc written; read-back incomplete",
                "Failed": "Disc written; read-back failed",
                "Cancelled": "Disc written; read-back cancelled",
            }.get(verification, "Disc written; verification unfinished")
            return WriteMessage(heading, result.error, warning=True)

        if result.status == "Cancelled":
            return WriteMessage("Disc written; operation cancelled", warning=True)

        if (
            result.error
            or result.warnings
            or result.completion_status
            in (
                "Failed",
                "Cancelled",
            )
        ):
            detail = result.error or next(iter(result.warnings), "")
            if not detail:
                detail = "The action after writing did not finish."
            return WriteMessage("Disc written with warnings", detail, warning=True)

        lines = ["Read-back: Matched"] if verification == "Matched" else []
        lines.extend(result.notes)
        return WriteMessage("Write successfully finished", "\n".join(lines))

    if result.simulated:
        return WriteMessage(
            "Test write successfully finished",
            next(iter(result.warnings), ""),
            warning=bool(result.warnings),
        )
    if result.status == "Cancelled":
        return WriteMessage("Write cancelled", result.error, warning=True)
    return WriteMessage("Write failed", result.error, warning=True)
