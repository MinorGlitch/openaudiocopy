import pytest

from openaudiocopy.importing.eac.records import ALPHABET, convert_row, decode_positions
from openaudiocopy.importing.transport import decode_record, encode_record


def packed(*values: int) -> str:
    return "".join(
        ALPHABET[(value >> shift) & 63] for value in values for shift in range(0, 36, 6)
    )


def test_metadata_split_precedence_nulls_and_units() -> None:
    record, notes = convert_row(
        {
            "cddbid": -1,
            "cdplayerini": None,
            "numtracks": 2,
            "leadout": 30150,
            "startpos": packed(150, 15150),
            "artist": "Various artists",
            "title": "O\ue001Brien",
            "track": "A / Legacy\ue000B / Second",
            "tracktitle": "Modern\ue000",
            "trackartist": "Stored\ue000",
            "trackcomposer": None,
            "extdisc": "",
            "exttrack": None,
            "conductor": "Conductor",
            "orchestra": "Ensemble",
            "publisher": "Publisher",
            "firsttracknumber": 8,
            "picture": b"\xff\xd8\xffsynthetic",
        }
    )

    assert record.metadata.title == "O'Brien"
    assert record.metadata.extended == "" and record.metadata.comment is None
    assert (
        record.metadata.conductor == "Conductor"
        and record.metadata.ensemble == "Ensemble"
    )
    assert record.metadata.track_number_start == 8

    assert record.tracks[0].title == "Modern" and record.tracks[0].artist == "Stored"
    assert record.tracks[1].title == "Second" and record.tracks[1].artist == "B"
    assert [track.number for track in record.tracks] == [1, 2]

    assert [track.start for track in record.tracks] == [0, 15000]
    assert [track.duration for track in record.tracks] == [15000, 15000]
    assert record.lead_out == 30000

    assert record.identifiers[0].value == "ffffffff"
    assert record.artwork[0].media_type == "image/jpeg"

    assert decode_record(encode_record(record)).content_hash == record.content_hash
    assert any(note.field == "Text" for note in notes)


def test_missing_toc_and_single_track_do_not_invent_geometry_or_compilation() -> None:
    record, _ = convert_row({"numtracks": 1, "track": "Solo", "artist": "One artist"})

    assert record.toc_hash is None and record.lead_out is None
    assert record.tracks[0].start is None and record.tracks[0].duration is None
    assert record.metadata.various_artists is None


@pytest.mark.parametrize("value", ["00000", "!00000", "00000z", "000000000000"])
def test_malformed_positions_fail(value: str) -> None:
    with pytest.raises(ValueError):
        decode_positions(value, 1)


def test_surplus_track_text_is_not_silently_discarded() -> None:
    with pytest.raises(ValueError, match="Too many track entries"):
        convert_row({"numtracks": 1, "tracktitle": "One\ue000Two"})
