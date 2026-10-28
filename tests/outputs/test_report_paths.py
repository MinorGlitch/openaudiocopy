"""One portable report policy, without changes to filesystem paths or metadata."""

from pathlib import PurePosixPath, PureWindowsPath

import pytest

from openaudiocopy.outputs.report_paths import ReportPaths


@pytest.mark.parametrize(
    ("root", "value", "expected"),
    [
        (
            "/Users/alice/Music/job",
            "/Users/alice/Music/job/flac/02 - Song.flac",
            "flac/02 - Song.flac",
        ),
        ("/home/alice/job", "/home/alice/job-other/song.wav", "song.wav"),
        ("/home/alice/job", "/home/alice/job/../secret/song.wav", "song.wav"),
        ("/home/alice/job", "/home/alice/job/a/../b/song.wav", "b/song.wav"),
        ("/home/alice/job", "../source/song.wav", "song.wav"),
        ("/home/alice/job", "~/Music/song.wav", "song.wav"),
        ("/home/alice/job", "flac/song.flac", "flac/song.flac"),
        (
            r"C:\Users\Alice\Music\job",
            r"c:\users\alice\music\job\flac\song.flac",
            "flac/song.flac",
        ),
        (r"C:\Users\Alice\job", r"D:\Personal\source.wav", "source.wav"),
        (
            r"\\host\share\Alice\job",
            r"\\host\share\Alice\job\flac\song.flac",
            "flac/song.flac",
        ),
        ("/home/alice/job", r"\\private-host\Alice\source.wav", "source.wav"),
        (None, "/Users/alice/song.wav", "song.wav"),
        (None, r"C:Personal\source.wav", "source.wav"),
    ],
)
def test_private_paths_are_portable_and_cannot_escape_root(
    root: str | None, value: str, expected: str
) -> None:
    assert ReportPaths(root).file(value) == expected
    assert ReportPaths(root, private=False).file(value) == value


def test_folder_and_executable_roles() -> None:
    paths = ReportPaths("/Users/alice/job")
    assert paths.folder("/Users/alice/job") == "."
    assert paths.folder("/Users/alice") == "[folder]"
    assert paths.executable("/Users/alice/job/custom/flac") == "flac"
    assert paths.executable(r"C:\Users\Alice\bin\flac.exe") == "flac.exe"
    assert paths.executable("") == ""


@pytest.mark.parametrize(
    "message",
    [
        "[Errno 13] Permission denied: '/Users/alice/My Music/song.wav'",
        'Failed to open "/home/alice/a quoted\'s file.wav"',
        r"Cannot write C:\Users\Alice\Music\song.wav",
        r"Cannot write C:Personal\Music\song.wav",
        "Cannot open </home/alice/Music/song.wav>",
        r"Encoder failed (\\private-host\Alice\file.wav)",
        "Cannot open filename=/home/alice/My Music/source.wav",
        "Unable to read ../Personal/source.wav",
        "Unable to read ~/Music/source.wav",
    ],
)
def test_unstructured_paths_are_omitted_as_a_whole(message: str) -> None:
    assert ReportPaths(None).diagnostic(message) == (
        "Details containing file paths omitted by privacy setting"
    )
    assert ReportPaths(None, private=False).diagnostic(message) == message


def test_path_free_diagnostics_remain_useful() -> None:
    message = "Track 2: C2 recovery exhausted after 16 reads; confidence 0/9"
    assert ReportPaths(None).diagnostic(message) == message


def test_report_projection_keeps_runtime_records_and_user_text_intact() -> None:
    source = PurePosixPath("/Users/alice/job/flac/song.flac")
    record = {
        "outputs": [{"path": source}],
        "preset": {"executable": r"C:\Users\Alice\bin\flac.exe"},
        "encoder": {"executable": PureWindowsPath(r"C:\Users\Alice\bin\flac.exe")},
        "destination": PurePosixPath("/Users/alice"),
        "failure": {"code": "output_io", "message": "Cannot write /Users/alice/job"},
        "options": ("-8", "--file=/Users/alice/secret.cfg"),
        "tags": {"values": (("COMMENT", "/My album/"), ("ARTIST", "Alice"))},
    }
    result = ReportPaths("/Users/alice/job").document(record)
    assert result["outputs"] == [{"path": "flac/song.flac"}]
    assert result["preset"] == {"executable": "flac.exe"}
    assert result["encoder"] == {"executable": "flac.exe"}
    assert result["destination"] == "[folder]"
    assert result["tags"] == {
        "values": [["COMMENT", "/My album/"], ["ARTIST", "Alice"]]
    }
    assert record["outputs"] == [{"path": source}]
    assert "/Users/alice" not in str(result)
