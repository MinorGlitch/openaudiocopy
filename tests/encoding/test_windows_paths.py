"""Long Windows paths reach external tools in extended-length form."""

from openaudiocopy.encoding.process import LONG_PATH, windows_argument


def test_a_long_drive_path_gains_the_extended_length_prefix() -> None:
    path = "C:\\Music\\" + "a" * LONG_PATH + "\\01 Track 01.mp3"

    assert windows_argument(path) == "\\\\?\\" + path


def test_short_paths_and_options_stay_as_they_are() -> None:
    assert (
        windows_argument("C:\\Music\\01 Track 01.mp3") == "C:\\Music\\01 Track 01.mp3"
    )
    assert windows_argument("-V2") == "-V2"
    # Long text that is not a drive path, such as an option value, is kept.
    value = "--tt=" + "x" * LONG_PATH
    assert windows_argument(value) == value
