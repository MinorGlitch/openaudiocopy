"""Default track naming uses the same portable component rules as templates."""

from openaudiocopy.core.models.naming import NamingSettings

from .naming import component, render


def output_filename(number: int, title: str) -> str:
    return component(f"{number:02d} - {component(title)}") + ".wav"


def named_track(
    *,
    number: int,
    title: str,
    performer: str,
    composer: str,
    frames: int,
    values: dict[str, str],
    naming: NamingSettings,
    index: int | None = None,
) -> str:
    seconds = frames // 44100
    fields = values | {
        "title": title,
        "artist": performer,
        "composer": composer,
        "tracknr1": str(number),
        "tracknr2": f"{number:02d}",
        "tracknr3": f"{number:03d}",
        "lengthmin": f"{seconds // 60:02d}",
        "lengthsec": f"{seconds % 60:02d}",
    }
    if index is not None:
        for key in ("tracknr1", "tracknr2", "tracknr3"):
            fields[key] += f".{index:02d}"
        if not any(
            f"%{key}%" in naming.track for key in ("tracknr1", "tracknr2", "tracknr3")
        ):
            raise ValueError(
                "Index filenames need a track-number token in the naming scheme"
            )
    return render(naming.track, fields, naming) + ".wav"
