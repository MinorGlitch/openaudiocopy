"""EAC's settings and TOC layout, populated only with native run facts."""

from datetime import datetime

from openaudiocopy.core.jobs.model import JobResult, RunDetails
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode

from .report_paths import ReportPaths

# Header used only when the user enables EAC log compatibility.
EAC_COMPATIBILITY_HEADER = "Exact Audio Copy V1.8 from 15. July 2024"


def msf(sectors: int) -> str:
    sign = "-" if sectors < 0 else ""
    minutes, remainder = divmod(abs(sectors), 75 * 60)
    seconds, frames = divmod(remainder, 75)
    return f"{sign}{minutes}:{seconds:02d}.{frames:02d}"


def pregap_time(sectors: int, *, frames: bool) -> str:
    sign = "-" if sectors < 0 else ""
    seconds, fraction = divmod(abs(sectors), 75)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if not frames:
        fraction = fraction * 100 // 75

    return f"{sign}{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def _fields(values: list[tuple[str, str]], *, width: int = 0) -> list[str]:
    width = max(width, max(len(label) for label, _ in values) + 1)
    return [f"{label:<{width}}: {value}" for label, value in values]


def _output_lines(details: RunDetails, paths: ReportPaths) -> list[str]:
    if not details.presets:
        return [
            "",
            *_fields(
                [
                    ("Used output format", "Internal WAV Routines"),
                    ("Sample format", "44.100 Hz; 16 Bit; Stereo"),
                ]
            ),
        ]

    lines: list[str] = []
    for preset in details.presets:
        configuration = next(
            (
                c
                for c in details.encoder_configurations
                if c.preset == preset.identifier
            ),
            None,
        )
        fields = [
            ("Used output format", preset.codec.upper()),
            ("Output preset", preset.name),
            ("Sample format", "44.100 Hz; 16 Bit; Stereo"),
            ("Add tags", "Yes" if preset.write_tags else "No"),
            ("Embed cover artwork", "Yes" if preset.embed_cover else "No"),
        ]
        if configuration is not None:
            fields.extend(
                [
                    (
                        "Command line compressor",
                        paths.executable(configuration.executable),
                    ),
                    ("Compressor version", paths.diagnostic(configuration.version)),
                    (
                        "Additional command line options",
                        " ".join(
                            paths.diagnostic(option) for option in configuration.options
                        ),
                    ),
                ]
            )
        else:
            fields.append(("Command line compressor", "Not initialized"))
        lines += ["", *_fields(fields)]

    return lines


def header_lines(result: JobResult) -> list[str]:
    paths = ReportPaths.for_job(result)
    details = result.details
    version = details.version if details is not None else ""
    lines = [f"OpenAudioCopy {version}".rstrip(), ""]
    if details is None:
        return lines + ["OpenAudioCopy extraction logfile", ""]

    report_name = "OpenAudioCopy"
    if details.eac_log_compatibility:
        lines[0] = EAC_COMPATIBILITY_HEADER
        report_name = "EAC"

    # Freeze the completion time so manual saving cannot change a signed report.
    reported = datetime.fromisoformat(
        details.finished_at or details.started_at
    ).astimezone()
    lines += [
        f"{report_name} extraction logfile from {reported.day}. "
        + reported.strftime("%B %Y, %H:%M"),
        "",
        f"{details.album.performer} / {details.album.title}",
        "",
        f"Used drive  : {details.drive.name}",
        "",
    ]

    settings = details.settings
    secure = settings.read_mode == ReadMode.SECURE
    reading = [("Read mode", "Secure" if secure else "Burst")]
    if secure:
        reading.extend(
            [
                (
                    "Utilize accurate stream",
                    "No" if settings.secure.align_reads else "Yes",
                ),
                (
                    "Defeat audio cache",
                    "Yes"
                    if settings.uses_cache_bypass(details.drive, result.operation)
                    else "No",
                ),
                ("Make use of C2 pointers", "Yes" if settings.secure.use_c2 else "No"),
            ]
        )
    lines += _fields(reading, width=24) + [""]
    fields = [
        ("Read offset correction", str(settings.read_offset_frames)),
        # The current reading pipeline clips to the available audio interval;
        # the saved, unimplemented overread preference does not change that.
        ("Overread into Lead-In and Lead-Out", "No"),
        (
            "Fill up missing offset samples with silence",
            "Yes" if settings.missing_samples == MissingSamples.PAD_SILENCE else "No",
        ),
        (
            "Delete leading and trailing silent blocks",
            "Yes" if details.trim_silence else "No",
        ),
        ("Null samples used in CRC calculations", "Yes"),
    ]
    if details.normalization.enabled:
        fields.append(("Normalize to", f"{details.normalization.target_percent} %"))
    fields += [
        (
            "Used interface",
            "Virtual audio disc"
            if result.virtual_source
            else "OpenAudioCopy hardware adapter",
        ),
        (
            "Gap handling",
            {
                GapPolicy.PREVIOUS: "Appended to previous track",
                GapPolicy.NEXT: "Appended to next track",
                GapPolicy.LEAVE_OUT: "Left out",
            }[settings.gap_policy],
        ),
    ]
    if details.output_mode in (OutputMode.IMAGE, OutputMode.RANGE, OutputMode.INDICES):
        fields = [(label, value) for label, value in fields if label != "Gap handling"]
    if details.catalog is not None:
        catalog = details.catalog
        fields.extend(
            (
                ("Catalog start position (seconds)", str(catalog.start_seconds)),
                ("Catalog file length (seconds)", str(catalog.length_seconds)),
                ("Fade in length (seconds)", str(catalog.fade_in_seconds)),
                ("Fade out length (seconds)", str(catalog.fade_out_seconds)),
            )
        )
    lines.extend(_fields(fields))
    if result.operation == ExtractionOperation.TEST:
        lines += ["", "Performing a test extraction only"]
    else:
        lines.extend(_output_lines(details, paths))
    if details.normalization.enabled or details.trim_silence:
        lines += [
            "",
            "Source read CRCs describe audio before output processing.",
            "AccurateRip and CUETools DB results describe "
            + (
                "source audio, not processed outputs."
                if details.trim_silence
                else "source audio, not normalized outputs."
            ),
        ]
    if details.catalog is not None:
        lines += [
            "",
            "Catalog excerpts; output CRCs include any fades.",
            "Source verification does not verify the processed catalog files.",
        ]
    lines += [
        "",
        "",
        "TOC of the extracted CD",
        "",
        "     Track |   Start  |  Length  | Start sector | End sector",
        "    ---------------------------------------------------------",
    ]
    for track in details.layout.tracks:
        lines.append(
            f"     {track.number:4d}  | {msf(track.start):>8} "
            f"| {msf(track.end - track.start):>8} | {track.start:9d} "
            f"   | {track.end - 1:8d}"
        )
    lines.append("")
    return lines
