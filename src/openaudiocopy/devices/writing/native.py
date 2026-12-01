"""Translate typed writing jobs to the packaged native recorder protocol."""

from dataclasses import asdict
from typing import cast

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.codes import validate_codes
from openaudiocopy.core.writing.devices import (
    PreparedDisc,
    Progress,
    Recorder,
    WritableMedia,
    WriteCapabilities,
    WriteCompletion,
    WriteOptions,
    check_media,
)
from openaudiocopy.outputs.replacement import file_sha256

from .protocol import MAX_DIAGNOSTICS, run_helper


def uppercase_cd_text(value: str) -> str:
    """Uppercase within ISO-8859-1, the only character set CD-Text is written in.

    Unicode uppercasing leaves that set for a few letters ("ÿ" becomes "Ÿ", "µ"
    becomes Greek "Μ") or changes the length ("ß" becomes "SS"). Those letters
    keep their original form.
    """
    result = []
    for character in value:
        upper = character.upper()
        if len(upper) == 1 and ord(upper) < 256:
            result.append(upper)
        else:
            result.append(character)
    return "".join(result)


def plan_message(disc: PreparedDisc, options: WriteOptions) -> dict[str, object]:
    project = disc.plan.project
    if options.codes:
        validate_codes(project)

    def text(value: str) -> str:
        if not options.cd_text:
            return ""
        return uppercase_cd_text(value) if options.uppercase else value

    def title(value: str, artist: str) -> str:
        if options.include_artist and artist:
            value = f"{artist} - {value}"
        return text(value)

    return {
        "pcm": str(disc.written_pcm),
        "lead_out": disc.plan.lead_out,
        "title": text(project.title),
        "performer": text(project.performer),
        "composer": text(project.composer),
        "catalog": project.catalog if options.codes else "",
        "tracks": [
            {
                "start": track.start,
                "index_one": track.index_one,
                "end": track.end,
                "indices": track.indices,
                "title": title(track.metadata.title, track.metadata.performer),
                "performer": text(track.metadata.performer),
                "composer": text(track.metadata.composer),
                "isrc": track.metadata.isrc if options.codes else "",
                "pre_emphasis": track.metadata.pre_emphasis,
                "copy_permitted": track.metadata.copy_permitted,
            }
            for track in disc.plan.tracks
        ],
    }


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("Invalid native recorder response")
    return cast(dict[str, object], value)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 32768:
        raise ValueError("Invalid native recorder name")
    return value


def _number(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 1000000:
        raise ValueError("Invalid native recorder measurement")
    return value


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("Invalid native recorder capability")
    return value


def _capability(capabilities: dict[str, object], name: str) -> bool | None:
    if name not in capabilities:
        raise ValueError("Invalid native recorder capability")

    # null: the recorder gave no answer for this feature.
    value = capabilities[name]
    if value is None:
        return None
    return _boolean(value)


def _recorder(value: object) -> Recorder:
    record = _object(value)
    return Recorder(_text(record.get("identifier")), _text(record.get("name")))


class NativeWriter:
    def discover(self, cancel: CancellationToken) -> tuple[Recorder, ...]:
        result = run_helper({"command": "discover"}, cancel, lambda _: None)
        if not isinstance(result, list) or len(result) > 256:
            raise ValueError("Invalid recorder list")
        recorders = tuple(_recorder(value) for value in result)
        if len({item.identifier for item in recorders}) != len(recorders):
            raise ValueError("Duplicate recorder identity")
        return recorders

    def inspect(self, recorder: Recorder, cancel: CancellationToken) -> WritableMedia:
        result = _object(
            run_helper(
                {"command": "inspect", "device": recorder.identifier},
                cancel,
                lambda _: None,
            )
        )
        actual = _recorder(result.get("recorder"))
        if actual.identifier != recorder.identifier:
            raise ValueError("The recorder response identifies a different device")
        capabilities = _object(result.get("capabilities"))
        speeds = result.get("speeds")
        if not isinstance(speeds, list) or len(speeds) > 4096:
            raise ValueError("Invalid writing speed list")
        return WritableMedia(
            recorder=actual,
            generation=_text(result.get("generation")),
            kind=_text(result.get("kind")),
            blank=_boolean(result.get("blank")),
            erasable=_boolean(result.get("erasable")),
            capacity=_number(result.get("capacity")),
            speeds=tuple(sorted({_number(value) for value in speeds} - {0})),
            capabilities=WriteCapabilities(
                **{
                    name: _capability(capabilities, name)
                    for name in WriteCapabilities.__dataclass_fields__
                }
            ),
        )

    def validate(
        self, disc: PreparedDisc, options: WriteOptions, cancel: CancellationToken
    ) -> None:
        if file_sha256(disc.written_pcm, cancel) != disc.written_sha256:
            raise ValueError("Prepared disc audio changed")
        run_helper(
            {"command": "validate", "plan": plan_message(disc, options)},
            cancel,
            lambda _: None,
        )

    def write(
        self,
        media: WritableMedia,
        disc: PreparedDisc,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
    ) -> WriteCompletion:
        check_media(media, disc.plan, options)
        self.validate(disc, options, cancel)
        warnings: list[str] = []
        diagnostics: list[str] = []
        result = run_helper(
            {
                "command": "write",
                "device": media.recorder.identifier,
                "generation": media.generation,
                "plan": plan_message(disc, options),
                **asdict(options),
            },
            cancel,
            progress,
            warning=warnings.append,
            diagnostic=diagnostics.append,
            # A simulation cannot ruin a disc, so it does not hold off sleep.
            prevent_sleep=not options.simulate,
        )
        completed = _object(result)
        if completed.get("complete") is not True:
            raise ValueError("The recorder did not complete writing")
        generation = completed.get("generation")
        if not isinstance(generation, str) or not generation or len(generation) > 32768:
            generation = None
        return WriteCompletion(
            generation=generation,
            warnings=tuple(warnings),
            diagnostics=tuple(diagnostics[-MAX_DIAGNOSTICS:]),
        )

    def erase(
        self, media: WritableMedia, cancel: CancellationToken, progress: Progress
    ) -> None:
        if media.kind != "CD-RW" or not media.erasable:
            raise ValueError("Choose an erasable CD-RW")
        result = run_helper(
            {
                "command": "erase",
                "device": media.recorder.identifier,
                "generation": media.generation,
            },
            cancel,
            progress,
        )
        if _object(result).get("complete") is not True:
            raise ValueError("The recorder did not complete erasing")
