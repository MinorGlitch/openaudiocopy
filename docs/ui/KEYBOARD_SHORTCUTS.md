# Keyboard shortcuts

Every menu command of the main window, the WAV editor and the CD Layout
Editor can have up to two keys. **OAC Options → Shortcuts** lists them by
window and menu, with a search field, and changes them. EAC's keys cannot be
changed, so this page is an OpenAudioCopy addition.

## Defaults

The main window uses Exact Audio Copy's keys. EAC's menus print some keys
that do nothing in EAC, and a few keys reach other commands than the menus
say. OpenAudioCopy follows what the keys do in EAC:

| Command | Key in EAC | EAC's menus print |
|---|---|---|
| Tools › Compare WAVs | Alt+C | Ctrl+W |
| Tools › Process WAV | Alt+E | Ctrl+E |
| Tools › Edit Tags and Filenames | Alt+A (EAC's tag editor) | — |
| Help › About | Ctrl+Alt+Shift+P | — |

The keys that only EAC's menus print do nothing in EAC. OpenAudioCopy keeps
them as additions: Shift+F5, Shift+F6 and Shift+F7 for the compressed
copies, Alt+F and Alt+X with their Shift variants, Ctrl+Shift+V, Ctrl+Q,
Shift+F1, Shift+F2, Alt+Z, Alt+F4, and Ctrl+W and Ctrl+E as second keys for
Compare WAVs and Process WAV. The menus show a command's first key.

Three keys do something other in EAC than its menus print:

- **Alt+Y** opens Get Lyrics From Metadata Provider, as in EAC. EAC's menu
  prints Alt+L beside Get Lyrics, a key that opens Edit CD Information in EAC,
  and Alt+Y beside Copy CD, which therefore has no key.
- **Alt+W** reaches no menu command in EAC. Write CD-R keeps the Alt+W its
  menu shows.
- **Alt+I** exports CD information to CDPLAYER.INI, although EAC's menu
  prints no key for it.

In [beginner mode](BEGINNER_MODE.md) the keys of the commands it hides do
nothing, as in EAC.

In EAC, the WAV editor and the CD Layout Editor have no keys of their own.
Their defaults are OpenAudioCopy's: Ctrl+O, Ctrl+S, Ctrl+Shift+S, Ctrl+W and,
in the editor, the usual editing keys.

### Keys before menu letters

In EAC a key wins over a menu's underlined letter. For example, Alt+T opens
Edit Extended Track Information. The user reaches the Tools menu by pressing
and releasing Alt, then T. Qt treats a key that is both a shortcut and a menu
letter as ambiguous and runs neither. OpenAudioCopy settles that clash in
favor of the active window's command. Alt+A, Alt+E, Alt+O and Alt+T rely on
this.

### Each system

The keys are written in Qt's portable form, where Ctrl is ⌘ on macOS.

- **Windows and Linux** use the keys above.
- **macOS** puts EAC's Ctrl keys on ⌘ and its Alt letters on ⌥⌘, because ⌥
  with a letter types a character on a Mac, such as ¬ for ⌥L. Some commands
  differ because macOS keeps their keys:
  - Exit is ⌘Q.
  - Compression Queue Control Center is ⌥⇧⌘Q.
  - Shuffle is ⇧⌘H, because ⌘H hides the app.
  - Compare WAVs has no ⌘W, because ⌘W closes windows there.
  - OAC Options is also ⌘,.
  - Help is ⌘?.

The page names keys the system is likely to take before the app sees them,
such as Alt+F4 on Windows, ⌘H on macOS, or Alt+F7 on many Linux desktops.
Copy Image keeps EAC's Alt+F7 there, so the page warns about it on Linux.

## Rules

- A shortcut is one key with its modifiers. A letter, digit or symbol needs
  Ctrl, Alt or Meta, because on its own it would be typed as text.
- Within one window, each key can start only one command. OK refuses
  conflicting keys and names the commands. The same key may start different
  commands in different windows.
- When the user presses OK, the changes reach every open window.

## Saved values

Each command has its own preference, `shortcuts/<window>/<command>`, where the
window is `main`, `editor` or `layout`:

- `default` follows the defaults of the running system, so a profile moved
  to another system keeps that system's keys;
- an empty value means no key;
- otherwise the keys are in Qt's portable text, separated by `; `.

Text that cannot be read falls back to the defaults.

## Code

- [`core/shortcuts`](../../src/openaudiocopy/core/shortcuts/): the commands and
  their defaults, key text, reserved keys and conflicts. It has no Qt.
- [`ui/shortcuts.py`](../../src/openaudiocopy/ui/shortcuts.py): applies the keys
  to each window's actions and settles clashes with menu letters.
- [`ui/settings/shortcuts.py`](../../src/openaudiocopy/ui/settings/shortcuts.py):
  the Shortcuts page.

Each window's menus are tables of command names: `MENUS` in `ui/menus.py`,
`EDITOR_MENUS` in `ui/editor/menus.py` and `LAYOUT_MENUS` in
`ui/writing/menus.py`. A test keeps them and the catalog in step.
