# Beginner mode

Beginner mode is Exact Audio Copy's reduced interface. It hides advanced
commands, option pages and options, and sets the hidden options to values a
beginner needs. OpenAudioCopy follows EAC 1.8.

## Turning it on and off

**OAC Options → Tools → Activate beginner mode, disable all advanced
features** switches it. Ticking the box asks whether to continue, because
turning the mode on resets some other options. No clears the box again. The
menus change when OK saves the options.

The last page of the Configuration Wizard offers **I am a beginner, make all
options as easy as possible**. As in EAC it is already ticked on a first
setup. A later run of the wizard shows the current mode.

Turning the mode off shows everything again. It does not restore the values
that turning it on changed. Without saved preferences the mode is off.

## What turning it on changes

These options take the values below, and their controls are hidden:

| Option | Value |
|---|---|
| Extraction: Fill up missing offset samples with silence | On |
| Extraction: Synchronize between tracks | On |
| General: Display times using frames | On |
| Offset / Speed: read or combined offset | Read sample offset correction |
| Offset / Speed: combined read/write offset | 0 |
| Offset / Speed: Overread into Lead-In and Lead-Out | Off |
| Writer: Write samples offset | 0 |

The Offset / Speed values change for every drive OpenAudioCopy has saved
values for, and for the general values that other drives use. A drive whose
read offset came from AccurateRip keeps its Offset / Speed choices, as in EAC.
Every saved write offset becomes 0. A drive's read offset is kept and still
corrects its reads, although its field is hidden.

EAC also turns off its additional external compression. In OpenAudioCopy the
output presets after the first stand for it. Only the first enabled preset
stays in use, and the others are kept unticked. The Configuration Wizard
leaves its own output presets as chosen, as EAC's wizard does.

EAC turns off Disable CD Autostart too. OpenAudioCopy has no such option.

## What it hides

- **OAC Options** leaves out the Catalog page. EAC also leaves out Additional
  Filename, which OpenAudioCopy has as an output preset's own folder.
- **Drive Options → Offset / Speed** keeps speed selection, Allow speed
  reduction during extraction and Use AccurateRip with this drive.
- **Drive Options → Writer** hides the write offset and Create Offset Test CD.
- **Output Presets** uses one preset at a time, which writes in the album
  folder. Ticking **Use this output preset** on one unticks the others.
- **Action** leaves out Catalog Selected Tracks, Copy Selected Tracks
  Index-Based, Detect Gaps, Test Gaps On Silence and the three gap choices.
  Create CUE Sheet keeps Single WAV File and **Multiple Track WAV Files**,
  which appends each gap to the track before it.
- **Tools** has one **Split WAV by CUE Sheet**, which splits with the gaps.
- **CD Layout Editor → Layout** has one **Append Files As New Track**, which
  starts each new track at index 1.

The keys of hidden commands do nothing: F3, F4, Alt+M, Alt+O, Alt+F,
Alt+Shift+F, Alt+X and Alt+Shift+X with EAC's keys. Commands OpenAudioCopy
adds stay in the menus.
