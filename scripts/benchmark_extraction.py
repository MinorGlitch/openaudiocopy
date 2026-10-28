"""Time complete offline extraction, including published and validated outputs."""

import argparse
import cProfile
import os
import pstats
import statistics
import tempfile
import time
from pathlib import Path

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.encoding import (
    AudioTags,
    FlacSettings,
    OutputPreset,
    front_cover,
)
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import ALBUMS, Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


def trial(args: argparse.Namespace) -> float:
    album = album_by_key(args.album)
    scenario = Scenario[args.scenario.upper()]
    token = CancellationToken()
    with tempfile.TemporaryDirectory(prefix="oac-extraction-benchmark-") as directory:
        root = Path(directory)
        workspace = open_workspace(root / "workspace", album, scenario)
        discovered = discover_drive_layout(workspace.drive, token)
        assert discovered.complete, discovered.issues
        drive = workspace.drive.with_layout(discovered.layout)
        assert drive.secure_settings is not None
        destination = root / "output"
        destination.mkdir()
        presets = (
            (OutputPreset(settings=FlacSettings(args.compression)),)
            if args.codec == "flac"
            else ()
        )
        operation = (
            ExtractionOperation.TEST_COPY
            if args.test_copy
            else ExtractionOperation.COPY
        )
        plan = make_plan(
            drive.info,
            drive.layout,
            list(range(1, len(album.seconds) + 1)),
            {track.number: track.title or "" for track in workspace.record.tracks},
            destination,
            ExtractionSettings(
                use_accuraterip=True,
                use_ctdb=True,
                allow_ctdb_repair=scenario == Scenario.DAMAGED,
                read_mode=ReadMode.SECURE,
                secure=drive.secure_settings,
            ),
            output_mode=OutputMode.IMAGE if args.image else OutputMode.TRACKS,
            create_cue=True,
            album=AlbumMetadata(
                title=workspace.record.metadata.title or "",
                performer=workspace.record.metadata.artist or "",
            ),
            performers={t.number: t.artist or "" for t in workspace.record.tracks},
            track_tags={t.number: t.tags for t in workspace.record.tracks},
            tags=AudioTags(
                values=workspace.record.tags,
                pictures=front_cover(
                    workspace.record.artwork[0].data
                    if workspace.record.artwork
                    else b""
                ),
            ),
            encodings=presets,
            encoding_workers=args.workers,
            operation=operation,
            normalization=NormalizationSettings(enabled=args.normalize),
        )
        ar = AccurateRipProvider(workspace.resources)
        ctdb = CTDBProvider(workspace.resources)
        profiler = cProfile.Profile() if args.profile else None
        if profiler is not None:
            profiler.enable()
        before = time.perf_counter()
        result = extract(
            plan,
            drive,
            token,
            lambda _: None,
            ar,
            FetchMode.OFFLINE,
            ctdb_provider=ctdb,
        )
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert all(track.output_checked for track in result.tracks)
        if args.test_copy:
            assert all(t.comparison == PassComparison.MATCH for t in result.tracks)
        if scenario == Scenario.DAMAGED:
            context = prepare_repair(plan, result, ctdb, FetchMode.OFFLINE, token)
            proposal = assess_repair(context, 1, ctdb, FetchMode.OFFLINE, token)
            repaired = apply_repair(proposal, token)
            assert repaired.outputs and all(
                output.path.is_file() for output in repaired.outputs
            )
        else:
            assert result.ctdb and all(
                r.status == VerificationStatus.VERIFIED for r in result.ctdb
            )
            assert all(
                p.accuraterip.status == VerificationStatus.VERIFIED
                for t in result.tracks
                for p in t.passes
            )
        duration = time.perf_counter() - before
        if profiler is not None:
            profiler.disable()
            pstats.Stats(profiler).strip_dirs().sort_stats("tottime").print_stats(15)
        assert result.outputs and all(
            output.path.is_file() for output in result.outputs
        )
        assert result.log_path is not None and result.log_path.is_file()
        return duration


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--album", choices=[a.key for a in ALBUMS], default="quick")
    parser.add_argument("--codec", choices=["wav", "flac"], default="wav")
    parser.add_argument("--compression", type=int, choices=range(9), default=5)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    parser.add_argument(
        "--scenario",
        choices=["clean", "recoverable", "cached", "damaged"],
        default="clean",
    )
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--test-copy", action="store_true")
    parser.add_argument("--normalize", action="store_true")
    parser.add_argument("--fast", action="store_true")
    parser.add_argument(
        "--profile",
        action="store_true",
        help="Profile calling thread; adds timing overhead",
    )
    parser.add_argument("--repetitions", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args()
    if args.normalize and args.scenario == "damaged":
        parser.error("Benchmark CTDB repair on unprocessed output")
    os.environ["OPENAUDIOCOPY_VIRTUAL_FAST"] = "1" if args.fast else "0"
    album = album_by_key(args.album)
    print(
        f"{album.label}; {args.codec}; {args.scenario}; "
        f"{'image' if args.image else 'tracks'}; "
        f"{'Test & Copy' if args.test_copy else 'Copy'}; "
        f"{'normalized' if args.normalize else 'unprocessed'}; "
        f"{'fast' if args.fast else 'normal'} virtual timing.\n"
        "Includes offline lookups, secure reads, matching, output validation, "
        "encoding, tags/artwork, publication and logs. "
        "Setup and cleanup are outside the timer.",
        flush=True,
    )
    times = []
    for _ in range(args.repetitions):
        elapsed = trial(args)
        times.append(elapsed)
        print(f"Completed and verified: {elapsed:.3f} s", flush=True)
    median = statistics.median(times)
    print(f"Median: {median:.3f} s; {sum(album.seconds) / median:.1f}x album duration")


if __name__ == "__main__":
    main()
