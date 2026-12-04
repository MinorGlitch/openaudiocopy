"""Keyboard shortcuts written as portable text, one key with its modifiers.

The text follows Qt's portable form, so "Ctrl" is the Command key on macOS and
"Meta" the Control key there. A shortcut is one key press: Exact Audio Copy
has no two-key sequences, and neither does OpenAudioCopy.
"""

import re

MODIFIERS = ("Meta", "Ctrl", "Alt", "Shift")
MODIFIER_NAMES = {name.casefold(): name for name in MODIFIERS} | {
    "control": "Ctrl",
}

NAMED_KEYS = (
    "Esc",
    "Tab",
    "Backspace",
    "Return",
    "Enter",
    "Ins",
    "Del",
    "Pause",
    "Print",
    "Home",
    "End",
    "Left",
    "Up",
    "Right",
    "Down",
    "PgUp",
    "PgDown",
    "Space",
    "Menu",
    *(f"F{number}" for number in range(1, 36)),
)
KEY_NAMES = {name.casefold(): name for name in NAMED_KEYS} | {
    "escape": "Esc",
    "insert": "Ins",
    "delete": "Del",
    "pageup": "PgUp",
    "pagedown": "PgDown",
}
# Printable keys other than letters and digits, as Qt names them.
SYMBOL_KEYS = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")

# Shortcuts in a list are separated the way Qt writes them.
SEPARATOR = "; "


def canonical_key(text: str) -> str:
    """Return one shortcut in canonical portable text, or raise ValueError.

    Modifiers come first in Qt's order, then the key. Letters are capitals.
    """
    text = text.strip()
    if not text:
        raise ValueError("A shortcut needs a key")

    # "Ctrl++" ends with the plus key itself.
    if text.endswith("++"):
        names, key = text[:-2].split("+") if text[:-2] else [], "+"
    else:
        *names, key = text.split("+")

    modifiers = set()
    for name in names:
        modifier = MODIFIER_NAMES.get(name.strip().casefold())
        if modifier is None or modifier in modifiers:
            raise ValueError(f"Not a modifier in {text!r}: {name!r}")
        modifiers.add(modifier)

    key = _key_name(key.strip(), text)
    if key not in KEY_NAMES.values() and not modifiers - {"Shift"}:
        # A letter, digit or symbol on its own would be typed as text.
        raise ValueError(f"{text!r} needs Ctrl, Alt or Meta: it is typed as text")

    ordered = [modifier for modifier in MODIFIERS if modifier in modifiers]
    return "+".join((*ordered, key))


def _key_name(key: str, text: str) -> str:
    if len(key) == 1 and (key.isascii() and key.isalnum() or key in SYMBOL_KEYS):
        return key.upper()

    name = KEY_NAMES.get(key.casefold())
    if name is None:
        raise ValueError(f"Unknown key in {text!r}: {key!r}")
    return name


def parse_keys(text: str) -> tuple[str, ...]:
    """Return the shortcuts of a saved list, in order and without repeats."""
    keys: list[str] = []
    for part in re.split(r";\s", text.strip()):
        if part.strip():
            key = canonical_key(part)
            if key not in keys:
                keys.append(key)
    return tuple(keys)


def format_keys(keys: tuple[str, ...]) -> str:
    return SEPARATOR.join(keys)


def modifiers_of(key: str) -> frozenset[str]:
    if key.endswith("++"):
        return frozenset(key[:-2].split("+")) - {""}
    return frozenset(key.split("+")[:-1])


def key_of(key: str) -> str:
    if key.endswith("++"):
        return "+"
    return key.split("+")[-1]
