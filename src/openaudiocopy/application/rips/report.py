"""File verification reports keep original checks separate from repaired results."""

import json
import os
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.verification import accuraterip_document, ctdb_document
from openaudiocopy.persistence.documents import report_header

from .model import RipCheck


def verification_report(check: RipCheck) -> dict:
    return {
        **report_header("verification"),
        "checked_at": datetime.now(UTC).isoformat(),
        "layout": {
            "starts": [track.start for track in check.plan.layout.tracks],
            "lead_out": check.plan.layout.lead_out,
        },
        "files": [
            {
                "name": item.source.path.name,
                "sha256": item.sha256,
                "frames": item.source.frames,
            }
            for item in check.plan.files
        ],
        "cue_sha256": check.plan.cue_sha256,
        "tracks": [
            {
                "number": track.number,
                "digest": asdict(track.digest),
                "accuraterip": accuraterip_document(track.accuraterip),
            }
            for track in check.result.tracks
        ],
        "ctdb": ctdb_document(check.result.ctdb),
    }


def report_text(report: dict) -> str:
    lines = ["OpenAudioCopy saved-rip verification", report["checked_at"], ""]
    for item in report["files"]:
        lines.extend((item["name"], f"   SHA-256 {item['sha256']}"))
    lines.append("")
    ctdb_tracks = {track["number"]: track for track in report["ctdb"].get("tracks", ())}
    for track in report["tracks"]:
        ar = track["accuraterip"]
        ctdb = ctdb_tracks.get(track["number"], {})
        pressing = ar.get("pressings")
        shifted = pressing["matches"] if pressing else ()
        status = ar["status"]
        if status != "Verified" and shifted:
            status = "Verified at offset"
        lines.append(
            f"Track {track['number']:02d} | AccurateRip: {status} | "
            f"CTDB: {ctdb.get('status', 'Unavailable')}"
        )
        if shifted:
            lines.append(f"   Original alignment: {ar['status']}")
        for match in shifted[:8]:
            lines.append(
                f"   AccurateRip v1, confidence {match['confidence']}, "
                f"{match['checksum']:08X}, offset {match['offset_frames']:+d} samples"
            )
        if len(shifted) > 8:
            lines.append(
                f"   {len(shifted) - 8} additional matching offsets in JSON report"
            )
        if pressing and pressing["checked_offsets"] < 2 * pressing["radius"]:
            lines.append(
                "   Some pressing offsets could not be checked: audio unavailable"
            )
        for match in ar.get("matches", ()):
            if match["confidence"] > 0:
                lines.append(
                    f"   AccurateRip v{match['version']}, "
                    f"confidence {match['confidence']}, {match['checksum']:08X}"
                )
        for match in ctdb.get("matches", ()):
            offset = match["offset_frames"]
            lines.append(
                f"   CTDB reference {match['entry_id']}, "
                f"confidence {match['confidence']}, "
                f"offset {offset if offset is not None else 'ambiguous'} samples"
            )
    lines.extend(("", f"CTDB: {report['ctdb']['status']}", report["ctdb"]["detail"]))
    if "repair" in report:
        repair = report["repair"]
        lines.extend(
            (
                "",
                "CTDB repair",
                f"Publication: {repair['status']}",
                f"Reference: {repair['entry_id']}",
                f"Corrected stereo frames: {repair['corrected_frames']}",
                "",
                "Verification of repaired audio",
                report_text(repair["after"]),
            )
        )
    return "\n".join(lines) + "\n"


def save_report(path: Path, report: dict, cancel: CancellationToken) -> None:
    if path.suffix.lower() not in (".txt", ".json"):
        raise ValueError("Save a verification report as .txt or .json")
    if path.suffix.lower() == ".json":
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        text = report_text(report)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
