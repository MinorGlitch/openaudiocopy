from pathlib import Path

import pytest
from mutagen.id3 import ID3, TPOS, TRCK

from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.naming import relative_name
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingSettings


def test_combined_id3_numbering_reaches_tagging_and_conversion_names(
    tagged_file: Path, tmp_path: Path
) -> None:
    if tagged_file.suffix != ".mp3":
        pytest.skip("ID3 input")
    tags = ID3(tagged_file)
    tags.add(TRCK(encoding=3, text=["2/12"]))
    tags.add(TPOS(encoding=3, text=["1/3"]))
    tags.save(tagged_file, v2_version=4)
    original = tagged_file.read_bytes()
    naming = NamingSettings(
        folder="CD %cdnumber% of %totalcds%", track="%tracknr2% of %numtracks%"
    )
    token = CancellationToken()
    plan = prepare_changes(scan_files((tagged_file,), token), {}, token, naming=naming)
    assert plan.files[0].destination.relative_to(tmp_path) == Path(
        "CD 1 of 3/02 of 12.mp3"
    )
    conversion = prepare_conversion(
        (tagged_file,),
        tmp_path,
        ConversionOptions(presets=(WAVE_OUTPUT,), naming=naming),
        token,
    )
    assert conversion.requests[0].destination.relative_to(conversion.directory) == Path(
        "wav/CD 1 of 3/02 of 12.wav"
    )
    assert tagged_file.read_bytes() == original


def test_separate_totals_take_precedence_without_changing_tags() -> None:
    tags = (
        ("TRACKNUMBER", "02/12"),
        ("DISCNUMBER", "1/3"),
        ("TOTALTRACKS", "14"),
        ("DISCTOTAL", "4"),
    )
    result = relative_name(
        Path("input.mp3"),
        tags,
        44100,
        NamingSettings(
            track="%tracknr2% of %numtracks%", folder="CD %cdnumber% of %totalcds%"
        ),
    )
    assert result == Path("CD 1 of 4/02 of 14")
