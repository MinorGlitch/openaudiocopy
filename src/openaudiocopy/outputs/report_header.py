"""EAC 1.8's log header, settings and TOC, populated only with native run facts."""

from datetime import datetime

from openaudiocopy.core.jobs.model import JobResult, RunDetails
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.encoding import OutputPreset, WaveSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode

from .report_native import NativeNotes
from .report_paths import ReportPaths

# Header used only when the user enables EAC log compatibility.
EAC_COMPATIBILITY_HEADER = "Exact Audio Copy V1.8 from 15. July 2024"

# EAC's own English month names, independent of the locale.
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

# Longest label of EAC's compression block. Its width does not shrink when
# the additional options line is left out.
COMPRESSION_LABEL_WIDTH = len("Additional command line options")

TOC_COLUMNS = "     Track |   Start  |  Length  | Start sector | End sector "
TOC_RULE = "    " + "-" * 57

# The arrangements whose settings block includes EAC's gap handling line.
TRACK_ARRANGEMENTS = (OutputMode.TRACKS, OutputMode.CATALOG)


def label_lines(values: list[tuple[str, str]], *, width: int = 0) -> list[str]:
    """Align a block of EAC labels to its longest label."""
    width = max(width, *(len(label) for label, _ in values))
    return [f"{label:<{width}} : {value}" for label, value in values]


def yes_no(value: bool) -> str:
    return "Yes" if value else "No"


def report_time(details: RunDetails) -> str:
    # Freeze the completion time so manual saving cannot change a signed report.
    reported = datetime.fromisoformat(
        details.finished_at or details.started_at
    ).astimezone()
    month = MONTHS[reported.month - 1]
    return (
        f"{reported.day}. {month} {reported.year}, "
        f"{reported.hour}:{reported.minute:02d}"
    )


def pregap_time(sectors: int, *, frames: bool) -> str:
    """EAC's pre-gap value: a sign character, then h:mm:ss with hundredths."""
    sign = "-" if sectors < 0 else " "
    seconds, fraction = divmod(abs(sectors), 75)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if not frames:
        fraction = fraction * 100 // 75

    return f"{sign}{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def gaps_detected(layout: DiscLayout) -> bool:
    return all(
        track.pregap_known for track in layout.tracks if track.kind == TrackKind.AUDIO
    )


def _centred(text: str, width: int) -> str:
    """Centre text in a TOC column, the odd space going to the left."""
    padding = width - len(text)
    left = padding - padding // 2
    return " " * left + text + " " * (padding // 2)


def _toc_time(sectors: int) -> str:
    minutes, remainder = divmod(sectors, 75 * 60)
    seconds, frames = divmod(remainder, 75)
    return f"{minutes:2d}:{seconds:02d}.{frames:02d}"


def toc_lines(layout: DiscLayout) -> list[str]:
    lines = ["TOC of the extracted CD", "", TOC_COLUMNS, TOC_RULE]
    for track in layout.tracks:
        lines.append(
            "    "
            + _centred(f"{track.number:2d}", 7)
            + "|"
            + _centred(_toc_time(track.start), 10)
            + "|"
            + _centred(_toc_time(track.end - track.start), 10)
            + "|"
            + _centred(f"{track.start:6d}", 13)
            + " |"
            + _centred(f"{track.end - 1:6d}", 11)
            + " "
        )
    return lines


def _read_mode_lines(job: JobResult, details: RunDetails) -> list[str]:
    settings = details.settings
    # Only Secure mode lists its drive features.
    if settings.read_mode != ReadMode.SECURE:
        return label_lines([("Read mode", settings.read_mode.label)])

    return label_lines(
        [
            ("Read mode", "Secure"),
            ("Utilize accurate stream", yes_no(not settings.secure.align_reads)),
            (
                "Defeat audio cache",
                yes_no(settings.uses_cache_bypass(details.drive, job.operation)),
            ),
            ("Make use of C2 pointers", yes_no(settings.secure.use_c2)),
        ]
    )


def _gap_handling(details: RunDetails) -> str:
    if not gaps_detected(details.layout):
        return "Not detected, thus appended to previous track"
    return {
        GapPolicy.PREVIOUS: "Appended to previous track",
        GapPolicy.NEXT: "Appended to next track",
        GapPolicy.LEAVE_OUT: "Left out",
    }[details.settings.gap_policy]


def _settings_lines(job: JobResult, details: RunDetails) -> list[str]:
    settings = details.settings
    fields = [
        ("Read offset correction", str(settings.read_offset_frames)),
        ("Overread into Lead-In and Lead-Out", yes_no(settings.overread)),
        (
            "Fill up missing offset samples with silence",
            yes_no(settings.missing_samples == MissingSamples.PAD_SILENCE),
        ),
        ("Delete leading and trailing silent blocks", yes_no(details.trim_silence)),
        ("Null samples used in CRC calculations", "Yes"),
    ]
    if details.normalization.enabled:
        fields.append(("Normalize to", f"{details.normalization.target_percent} %"))

    interface = "OpenAudioCopy hardware adapter"
    if job.virtual_source:
        interface = "Virtual audio disc"
    fields.append(("Used interface", interface))
    if details.output_mode in TRACK_ARRANGEMENTS:
        fields.append(("Gap handling", _gap_handling(details)))
    return label_lines(fields)


def _output_lines(
    details: RunDetails, preset: OutputPreset | None, paths: ReportPaths
) -> list[str]:
    if preset is None or isinstance(preset.settings, WaveSettings):
        return label_lines(
            [
                ("Used output format", "Internal WAV Routines"),
                ("Sample format", "44.100 Hz; 16 Bit; Stereo"),
            ]
        )

    configuration = next(
        (
            item
            for item in details.encoder_configurations
            if item.preset == preset.identifier
        ),
        None,
    )
    executable = preset.executable
    options = ""
    if configuration is not None:
        executable = configuration.executable
        options = " ".join(paths.diagnostic(option) for option in configuration.options)
    # EAC's bitrate and quality lines describe its own encoder table. They are
    # left out rather than given values OpenAudioCopy does not have.
    fields = [
        ("Used output format", "User Defined Encoder"),
        ("Add ID3 tag", yes_no(preset.extension == ".mp3" and preset.write_tags)),
        ("Command line compressor", paths.executable(executable)),
    ]
    if options:
        fields.append(("Additional command line options", options))
    return label_lines(fields, width=COMPRESSION_LABEL_WIDTH)


def _native_setting_notes(
    details: RunDetails, preset: OutputPreset | None, notes: NativeNotes
) -> None:
    if preset is not None:
        notes.setting("Output preset", f"{preset.name} ({preset.codec})")
        notes.setting("Add tags", yes_no(preset.write_tags))
        notes.setting("Embed cover artwork", yes_no(preset.embed_cover))
        configuration = next(
            (
                item
                for item in details.encoder_configurations
                if item.preset == preset.identifier
            ),
            None,
        )
        if configuration is not None and configuration.version:
            notes.setting("Compressor version", configuration.version)
    if details.catalog is not None:
        catalog = details.catalog
        notes.setting("Catalog start position (seconds)", str(catalog.start_seconds))
        notes.setting("Catalog file length (seconds)", str(catalog.length_seconds))
        notes.setting("Fade in length (seconds)", str(catalog.fade_in_seconds))
        notes.setting("Fade out length (seconds)", str(catalog.fade_out_seconds))
        notes.general("Catalog excerpts; output CRCs include any fades.")
        notes.general(
            "Source verification does not verify the processed catalog files."
        )
    if details.normalization.enabled or details.trim_silence:
        notes.general("Source read CRCs describe audio before output processing.")
        processed = (
            "source audio, not processed outputs."
            if details.trim_silence
            else "source audio, not normalized outputs."
        )
        notes.general("AccurateRip and CUETools DB results describe " + processed)


def header_lines(
    job: JobResult, preset: OutputPreset | None, notes: NativeNotes
) -> list[str]:
    details = job.details
    version = details.version if details is not None else ""
    title = f"OpenAudioCopy {version}".rstrip()
    if details is None:
        return [title, "", "OpenAudioCopy extraction logfile", ""]

    paths = ReportPaths.for_job(job)
    heading = "OpenAudioCopy extraction logfile from "
    if details.eac_log_compatibility:
        title = EAC_COMPATIBILITY_HEADER
        heading = "EAC extraction logfile from "
    artist = details.album.performer or "-"
    album = details.album.title or "-"
    lines = [
        title,
        "",
        heading + report_time(details),
        "",
        f"{artist} / {album}",
        "",
        f"Used drive  : {details.drive.name}",
        "",
        *_read_mode_lines(job, details),
        "",
        *_settings_lines(job, details),
        "",
    ]
    if job.operation == ExtractionOperation.TEST:
        lines.append("Performing a test extraction only")
    else:
        lines.extend(_output_lines(details, preset, paths))
    _native_setting_notes(details, preset, notes)

    lines += ["", "", *toc_lines(details.layout), "", ""]
    return lines
