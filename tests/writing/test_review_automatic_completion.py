from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter

from .test_preparation import wave_file


def test_readback_rejects_a_replacement_with_matching_audio(tmp_path: Path) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    backend.insert(CONDITIONS[1], token)

    def replacement(identifier: str, cancel: CancellationToken) -> AudioDrive:
        # The written disc is damaged. A clean replacement has the same TOC,
        # so only its insertion identity distinguishes it before comparison.
        with backend.path.open("r+b") as image:
            image.seek(150 * 2352 + 1000)
            value = image.read(1)
            image.seek(-1, 1)
            image.write(bytes([value[0] ^ 1]))
        backend.media = replace(backend.media, generation=uuid4().hex)
        return backend.load(identifier, cancel)

    service = WritingService(
        backend,
        tmp_path / "jobs",
        replacement,
        backend.reserve,
        finish_disc=backend.finish,
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(),
        token,
        lambda _: None,
    )

    assert result.written
    assert result.verification_status == "Failed"
    assert result.verification is None
