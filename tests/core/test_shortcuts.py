"""Shortcut keys, their defaults on each system, and saved changes."""

import pytest

from openaudiocopy.core.shortcuts import (
    BY_KEY,
    COMMANDS,
    DEFAULT,
    Platform,
    Scope,
    ShortcutCommand,
    assignments,
    canonical_key,
    check_shortcuts,
    conflicts,
    current_platform,
    default_keys,
    format_keys,
    parse_keys,
    reserved_reason,
    saved_keys,
    saved_value,
)


def main(name: str) -> ShortcutCommand:
    return BY_KEY[Scope.MAIN, name]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("shift+ctrl+v", "Ctrl+Shift+V"),
        ("Ctrl+Shift+Alt+P", "Ctrl+Alt+Shift+P"),
        ("Alt+Shift+F7", "Alt+Shift+F7"),
        ("Shift+Delete", "Shift+Del"),
        ("Control+,", "Ctrl+,"),
        ("Ctrl++", "Ctrl++"),
        ("F1", "F1"),
        ("Backspace", "Backspace"),
        ("Meta+Ctrl+a", "Meta+Ctrl+A"),
    ],
)
def test_shortcuts_are_written_in_qt_portable_order(text: str, expected: str) -> None:
    assert canonical_key(text) == expected


@pytest.mark.parametrize(
    "text", ["A", "Shift+A", "", "Ctrl+", "Hyper+A", "Ctrl+Ctrl+A"]
)
def test_text_and_unknown_keys_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        canonical_key(text)


def test_a_saved_list_keeps_its_order_and_drops_repeats() -> None:
    keys = parse_keys("Alt+C; Ctrl+W; alt+c")

    assert keys == ("Alt+C", "Ctrl+W")
    assert parse_keys(format_keys(keys)) == keys
    assert parse_keys("Ctrl+;; Alt+B") == ("Ctrl+;", "Alt+B")


def test_eac_key_table_wins_over_its_menu_text() -> None:
    windows = Platform.WINDOWS

    # EAC's menus print Ctrl+W and Ctrl+E; the keys that work are Alt+C and Alt+E.
    assert default_keys(main("compare_wavs"), windows) == ("Alt+C", "Ctrl+W")
    assert default_keys(main("process_wav"), windows) == ("Alt+E", "Ctrl+E")
    # Keys EAC assigns that no menu shows.
    assert default_keys(main("tag_files"), windows) == ("Alt+A",)
    assert default_keys(main("about"), windows) == ("Ctrl+Alt+Shift+P",)
    # Keys only EAC's menus print are kept.
    assert default_keys(main("copy_compressed"), windows) == ("Shift+F5",)
    assert default_keys(main("compression_queue"), windows) == ("Ctrl+Q",)


def test_mac_defaults_move_typed_alt_keys_onto_command() -> None:
    mac = Platform.MACOS

    assert default_keys(main("cd_information"), mac) == ("Ctrl+Alt+L",)
    assert default_keys(main("catalog_compressed"), mac) == ("Ctrl+Alt+Shift+F",)
    assert default_keys(main("select_all"), mac) == ("Ctrl+A",)
    assert default_keys(main("image_wav"), mac) == ("Alt+F7",)
    assert default_keys(main("quit"), mac) == ("Ctrl+Q",)
    assert default_keys(main("compare_wavs"), mac) == ("Ctrl+Alt+C",)
    assert default_keys(main("shuffle"), mac) == ("Ctrl+Shift+H",)


@pytest.mark.parametrize("platform", list(Platform))
def test_defaults_give_each_key_to_one_command_per_window(platform: Platform) -> None:
    defaults = {command: default_keys(command, platform) for command in COMMANDS}

    assert conflicts(defaults) == ()
    for command, keys in defaults.items():
        assert all(canonical_key(key) == key for key in keys), command


def test_only_copy_image_meets_a_reserved_key_by_default() -> None:
    reserved = {
        (platform, command.name, key)
        for platform in Platform
        for command in COMMANDS
        for key in default_keys(command, platform)
        if reserved_reason(key, command.name, platform)
    }

    # EAC's Alt+F7 moves windows on many Linux desktops; the page warns.
    assert reserved == {(Platform.LINUX, "image_wav", "Alt+F7")}
    assert reserved_reason("Alt+F4", "quit", Platform.WINDOWS) == ""
    assert reserved_reason("Alt+F4", "rename", Platform.WINDOWS)
    assert reserved_reason("Meta+E", "rename", Platform.WINDOWS)


def test_saved_values_read_defaults_none_and_own_keys() -> None:
    command = main("compare_wavs")
    linux = Platform.LINUX

    assert saved_keys(DEFAULT, command, linux) == ("Alt+C", "Ctrl+W")
    assert saved_keys("", command, linux) == ()
    assert saved_keys("Ctrl+Shift+W", command, linux) == ("Ctrl+Shift+W",)
    # Unreadable text keeps the defaults instead of losing the command.
    assert saved_keys("Ctrl+Nothing", command, linux) == ("Alt+C", "Ctrl+W")

    assert saved_value(("Alt+C", "Ctrl+W"), command, linux) == DEFAULT
    assert saved_value((), command, linux) == ""
    assert saved_value(("F6", "F6"), command, linux) == "F6"


def test_a_key_given_to_two_commands_of_a_window_is_refused() -> None:
    saved = {
        main("compare_wavs").setting_key: "Alt+T",
        # The same key in another window is fine.
        BY_KEY[Scope.EDITOR, "open"].setting_key: "Alt+T",
    }

    def read(key: str) -> object:
        return saved.get(key, DEFAULT)

    found = conflicts(assignments(read, Platform.LINUX))
    assert [(c.scope, c.key) for c in found] == [(Scope.MAIN, "Alt+T")]
    assert {c.name for c in found[0].commands} == {
        "compare_wavs",
        "extended_information",
    }
    with pytest.raises(ValueError, match="Main window: Alt\\+T"):
        check_shortcuts(read, Platform.LINUX)


@pytest.mark.parametrize(
    ("name", "platform"),
    [
        ("darwin", Platform.MACOS),
        ("win32", Platform.WINDOWS),
        ("linux", Platform.LINUX),
    ],
)
def test_the_running_system_is_recognised(name: str, platform: Platform) -> None:
    assert current_platform(name) is platform
