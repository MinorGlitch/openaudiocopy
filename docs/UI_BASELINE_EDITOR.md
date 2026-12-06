# Editor UI baseline

The reference is EAC 1.8's editor menus and dialogs and the results of its
effects. This pass changes the controls and command scopes, using the existing
portable editor algorithms.

| Screen or command | OpenAudioCopy change |
| --- | --- |
| Normalize Level | Percentage input replaces the dBFS input. The accepted percentage is converted to the native peak target. |
| Insert Silence | Exact stereo sample count with a live duration display replaces the seconds-only prompt. |
| Correct DC Offset | Independent left and right corrections in sample values, plus automatic measurement. |
| Glitch Removal | Vertical sensitivity control. Moving the fader gives the sensitivity `trunc(10^(position/10))` for positions 10 through 40, the same values as EAC's fader. The exact numeric field remains available. |
| Equalize | Eight vertical frequency faders, a separate master fader and Reset Values replace the list of nine numeric rows. |
| Noise Reduction | Vertical attenuation control. The existing signal threshold remains available. |
| Pop Detection settings | Sensitivity and length controls now reach the existing background detector. Previously both settings were fixed. |
| Pop Detection results | Modeless left/right position list. Clicking or activating a position selects that region in the existing canvas. |
| Process File / Process Selection | Normalize and DC correction process the whole document. Glitch repair, pop detection, noise reduction, equalization, fades, reversal and other selection commands retain their selected range. |

## Preserved behavior and deliberate differences

- Effect dialogs prepare a preview. Apply commits that edit to the working
  document; Discard leaves the audio unchanged. Saving is a separate action.
- Automatic DC measurement runs when preparing the preview, on the existing
  worker. Its Autodetect control is a mode checkbox, rather than EAC's button that
  measures and fills the fields. Manual corrections remain independently editable.
- Pop analysis keeps playback available. Its result list never changes the
  selection merely by appearing or refreshing. Existing canvas markers and the
  compact results chooser remain available. Closing the editor also closes its
  result list.
- The pop-length control accepts 8 through 1,024 samples, which is the portable
  detector's supported range. EAC's slider can produce 0 through
  1,024. Unsupported values are not offered.
- Numeric fields supplement the faders. The equalizer bands keep one decimal
  place and the master keeps two. Glitch thresholds entered numerically are not
  rounded until the user moves the logarithmic fader.
- Normalize accepts 0.0001% through 100%, matching the existing -120 through
  0 dBFS processing range. It does not offer zero as an invalid logarithmic target.
- Selection commands use the full document when no range is selected, preserving
  the existing editor convention. Process File commands use the full document
  even when a selection is present. Both honor the edit-channel selection.
- The main editor remains a separate modeless window with native OS menus.
  Spectrograms, mel scale, waveform channel choices, transport, volume, meters,
  compact layout, clipboard export and playback-follow behavior are unchanged.

## Editable copies of extraction results

`EditorWindow(source_copy=True, initial_effect=..., initial_effect_name=...)`
opens a protected working copy and starts the ordinary preview worker after
loading. Saving requires another destination and rejects both the original path
and another path to that same file. The decoded sample storage is shared until
an edit requires new audio. The original extraction files and reports are not
rewritten by this entry point.

This supports the extraction error dialog's Glitch Removal entry while keeping
edited audio separate from measured drive reads. The saved editor report alone
does not establish extraction-time repair behavior, which is a separate step
from the editor's glitch removal.

## Extended editor operations

The editor now implements Paste Mix, Find & Replace, Smooth Selection,
Replace Frequencies, Echo, Reverb, Phaser, Flanger and both peak-range commands.
All edits use the existing worker, preview/apply and undo path. The separate
clipboard, delay and noise controls expose only their actual settings.

Noise-profile files can be loaded and saved from File. Native `.oacnoise` files
preserve the analysis settings; original EAC `.nrp` files are imported. During a
Noise Reduction preview, Process Selection offers Listen to Removed Noise and
Export Removed Noise. Both use the difference between original and preview PCM,
without running the filter again or applying an edit.

See [EDITOR_EXTENDED_EFFECTS.md](EDITOR_EXTENDED_EFFECTS.md),
[EDITOR_SEARCH_MIX.md](EDITOR_SEARCH_MIX.md) and
[EDITOR_NOISE_TOOLS.md](EDITOR_NOISE_TOOLS.md) for their behavior and deliberate
corrections. Peak audition uses the ordinary transport and stops at the end of
the passage; EAC repeats that passage until stopped.

## Validation

The parameter tests check the actual values passed to the portable effects,
including percentage normalization, logarithmic glitch sensitivity, channel DC
correction, equalizer reset, exact inserted sample counts and pop settings.
Editor integration tests check worker execution, file versus selection scope,
cancelled settings, unchanged selection after analysis and result-window cleanup.
The existing effect and playback tests continue to cover their processing paths.

The parameter windows were rendered and inspected using Qt's offscreen platform.
Native fonts and control metrics can differ between operating systems.
