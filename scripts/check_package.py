"""Check the built wheels together in a clean environment, outside the checkout."""

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from build_packages import workspace_projects
from packaging.utils import canonicalize_name, parse_wheel_filename

SMOKE = """
import base64
import json
import struct
import sys
from pathlib import Path
import openaudiocopy
if sys.platform == 'darwin':
    from openaudiocopy_optical import MacOSDrive
    assert callable(MacOSDrive)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.application.extraction import extract
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.encoding import (
    AlacSettings, OpusSettings, Mp3Settings, OutputPreset,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.models.recovery import ReadMode, RecoveryStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc
from openaudiocopy.devices.virtual import demonstration_drive
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient

# Exercise the installed native writer without enumerating physical recorders.
import wave
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import VirtualWriter
writer_source = Path.cwd() / 'writer source.wav'
with wave.open(str(writer_source), 'wb') as output:
    output.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
    output.writeframes(bytes(300 * 2352))
writer = VirtualWriter(Path.cwd() / 'recorder')
writing = WritingService(writer, writer.root / 'jobs', writer.load, writer.reserve)
token = CancellationToken()
written = writing.write(open_files((writer_source,), token), writer.media,
    WriteOptions(), token, lambda _: None)
assert written.written and written.verification_status == 'Matched', written.error

class FixtureTransport:
    def __init__(self):
        self.calls = 0

    def send(self, request, cancel):
        cancel.check()
        self.calls += 1
        return Response(200, Path(sys.argv[2]).read_bytes())

transport = FixtureTransport()
provider = AccurateRipProvider(ResourceClient(
    transport, ResponseCache(Path.cwd() / 'service-cache.sqlite3'),
))

assert not any(name.startswith('PySide6') for name in sys.modules)

reference = json.loads(Path(sys.argv[3]).read_text())['rows'][0]
ctdb_disc = CTDBDisc(start_sector=0, offsets=(0, 20), sectors=reference['sectors'])
assert ctdb_disc.identifier == reference['tocid']
ctdb_audio = CTDBAccumulator(ctdb_disc)
state = 0x31415926
for sector in range(ctdb_disc.sectors):
    block = bytearray()
    for _ in range(588):
        state ^= (state << 13) & 0xFFFFFFFF
        state ^= state >> 17
        state ^= (state << 5) & 0xFFFFFFFF
        block.extend(struct.pack('<I', state))
    ctdb_audio.update(sector * 588, bytes(block), observed=True)
for check in reference['checks']:
    assert ctdb_audio.crc(check['offset']) == int(check['crc32'], 16)
    assert ctdb_audio.syndrome(check['offset']) == struct.unpack(
        '<16H', base64.b64decode(check['syndrome']),
    )
assert not any(name.startswith('PySide6') for name in sys.modules)
from openaudiocopy.core.repair.ctdb.analysis import analyze
from openaudiocopy.core.repair.ctdb.records import parse_recovery
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.verification.ctdb.model import CTDBEntry
from openaudiocopy.core.extraction.samples import PcmBlock
repair_row = json.loads(Path(sys.argv[4]).read_text())['rows'][0]
repair_check = next(c for c in repair_row['checks'] if c['offset'] == 0)
repair_disc = CTDBDisc(0, (0, 20), repair_row['sectors'])
state = 0x31415926
original = bytearray()
for _ in range(repair_disc.frames):
    state ^= (state << 13) & 0xFFFFFFFF
    state ^= state >> 17
    state ^= (state << 5) & 0xFFFFFFFF
    original.extend(struct.pack('<I', state))
damaged = bytearray(original)
damaged[50000] ^= 7
repair_audio = CTDBAccumulator(repair_disc)
repair_audio.update(0, bytes(damaged), observed=True)
repair_entry = CTDBEntry(42, 9, int(repair_check['crc32'], 16), struct.unpack(
    '<16H', base64.b64decode(repair_check['syndrome'])))
repair_record = parse_recovery(Path(sys.argv[5]).read_bytes(), repair_entry)
repair_plan = analyze(repair_audio, repair_record, CancellationToken())
assert AudioPatch(repair_plan).apply(PcmBlock(0, bytes(damaged), True)).pcm == original
assert not any(name.startswith(('PySide6', 'clr')) for name in sys.modules)
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.lookup import LookupStatus
for album in ALBUMS:
    workspace = open_workspace(Path.cwd() / 'virtual-workspace', album, Scenario.CLEAN)
    assert workspace.record.artwork
    snapshot = AccurateRipProvider(workspace.resources).lookup(
        disc_id(workspace.drive.layout), CancellationToken(), FetchMode.OFFLINE,
    )
    assert snapshot.status == LookupStatus.AVAILABLE
assert not any(name.startswith(('PySide6', 'clr')) for name in sys.modules)

drive = demonstration_drive(read_latency=0)
plan = make_plan(
    drive.info,
    drive.layout,
    [1, 2, 3],
    {},
    Path.cwd(),
    ExtractionSettings(read_mode=ReadMode.SECURE),
)
result = extract(
    plan, drive, CancellationToken(), lambda event: None, provider, FetchMode.ONLINE,
)
assert transport.calls == 1
assert not any(name.startswith('PySide6') for name in sys.modules)
assert result.phase == JobPhase.COMPLETED
assert all(
    track.accuraterip.status == VerificationStatus.VERIFIED for track in result.tracks
)
assert all(
    track.recovery.status == RecoveryStatus.CONSISTENT for track in result.tracks
)

image_plan = make_plan(
    drive.info, drive.layout, [1, 2, 3], {}, Path.cwd(),
    ExtractionSettings(read_mode=ReadMode.SECURE), output_mode=OutputMode.IMAGE,
    operation=ExtractionOperation.TEST_COPY,
    encodings=(OutputPreset(),),
)
image_result = extract(
    image_plan, drive, CancellationToken(), lambda event: None,
    provider, FetchMode.OFFLINE,
)
assert image_result.phase == JobPhase.COMPLETED
assert len(image_result.outputs) == len(image_result.cue_sheets) == 1
assert image_result.outputs[0].path.is_file()
assert image_result.outputs[0].path.suffix == '.flac'
assert image_result.outputs[0].encoder_version == 'flac 1.5.0'
assert not image_result.retained_audio
assert image_result.log_path.is_file()
assert all(track.comparison == PassComparison.MATCH for track in image_result.tracks)
assert image_result.cue_sheets[0].is_file()
assert all(
    track.accuraterip.status == VerificationStatus.VERIFIED
    and track.output_checked and track.file_range is not None
    for track in image_result.tracks
)
assert not any(name.startswith('PySide6') for name in sys.modules)


from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.audiofiles.validation import check_audio
from openaudiocopy.core.models.codec import ValidationKind
# Each image rip gets its own folder: the app refuses to overwrite the
# CUE sheet an earlier image rip left in the same place.
mp3_folder = Path.cwd() / "mp3-image"
mp3_folder.mkdir()
mp3_plan = make_plan(
    drive.info, drive.layout, [1, 2, 3], {}, mp3_folder,
    output_mode=OutputMode.IMAGE,
    encodings=(OutputPreset(identifier='mp3', settings=Mp3Settings()),),
)
mp3_result = extract(
    mp3_plan, drive, CancellationToken(), lambda _: None,
    provider, FetchMode.OFFLINE,
)
assert mp3_result.phase == JobPhase.COMPLETED, mp3_result.failure
mp3_output = mp3_result.outputs[0]
assert mp3_output.validation.kind == ValidationKind.LOSSY_AUDIO
decoded_mp3 = check_audio(FileSource.inspect(mp3_output.path), CancellationToken())
assert decoded_mp3 == mp3_output.validation.decoded
assert mp3_output.validation.decoded.frames == mp3_output.digest.frames

for codec, settings in (("alac", AlacSettings()), ("opus", OpusSettings())):
    codec_plan = make_plan(
        drive.info, drive.layout, [1], {}, Path.cwd(),
        encodings=(OutputPreset(identifier=codec, settings=settings),),
    )
    encoded = extract(
        codec_plan, drive, CancellationToken(), lambda _: None,
        provider, FetchMode.OFFLINE,
    )
    assert encoded.phase == JobPhase.COMPLETED, encoded.failure
    output = encoded.outputs[0]
    actual = check_audio(FileSource.inspect(output.path), CancellationToken())
    assert actual == output.validation.decoded
    assert actual.frames == output.digest.frames
    if codec == "alac":
        assert actual == output.digest
    else:
        assert output.validation.encoded_sample_rate == 48000

from PySide6.QtWidgets import QApplication
import sqlce
from openaudiocopy.importing.database import prepare_database
from openaudiocopy.importing.profiles import read_profile
from openaudiocopy.library.repository import Library
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow

assert Path(openaudiocopy.__file__).is_relative_to(Path(sys.prefix))
assert Path(sqlce.__file__).is_relative_to(Path(sys.prefix))
profile = read_profile(Path(sys.argv[1]))
assert profile.settings.get('extraction/recovery_quality') == 'high'
root = Path.cwd()
app = QApplication([])
window = MainWindow(
    settings=Preferences(root / 'current.cfg'), library_path=root / 'library.sqlite'
)
window.controller.load_demo()
assert not window.drive.buttons['metadata'].icon().isNull()
assert window.drive.provider_selector.menu() is not None
window.show()
app.processEvents()
window.close()
assert Library(root / 'library.sqlite').count() == 0
bad = root / 'malformed.sdf'
bad.write_bytes(bytes(4096))
try:
    prepare_database(bad)
except ValueError:
    pass
else:
    raise AssertionError('Malformed database was accepted')
print(
    'Installed track/image/CUE extraction, AccurateRip/CTDB verification and repair, '
    'Qt resources, '
    'reader and isolated worker passed.'
)
"""


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    wheels = sorted((root / "dist").glob("*.whl"))
    projects = workspace_projects(root)
    expected = {
        canonicalize_name(
            tomllib.loads((p / "pyproject.toml").read_text())["project"]["name"]
        )
        for p in projects
    }
    names = [parse_wheel_filename(wheel.name)[0] for wheel in wheels]
    if set(names) != expected or len(names) != len(expected):
        raise RuntimeError(
            "Build current-platform workspace wheels with scripts/build_packages.py"
        )

    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is required for the package check")

    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-wheel-check-") as temporary:
        directory = Path(temporary)
        venv = directory / "venv"
        constraints = directory / "runtime-constraints.txt"
        subprocess.run(
            [
                uv,
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-workspace",
                "--no-hashes",
                "--output-file",
                str(constraints),
            ],
            cwd=root,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run([uv, "venv", "--python", sys.executable, str(venv)], check=True)
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(python),
                "--constraint",
                str(constraints),
                *map(str, wheels),
            ],
            check=True,
        )
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                SMOKE,
                str(root / "tests/fixtures/eac/fresh-EACV1300-1-2-1.cfg"),
                str(root / "tests/fixtures/accuraterip/virtual-disc.bin"),
                str(root / "tests/fixtures/ctdb/reference.json"),
                str(root / "tests/fixtures/ctdb/repair/reference.json"),
                str(root / "tests/fixtures/ctdb/repair/recovery.bin"),
            ],
            cwd=directory,
            env=environment,
            check=True,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
