# Configuration wizard

OAC → Configuration Wizard configures drives, output presets, metadata, verification,
filenames and the output directory. It opens on ordinary first launch until Finish
succeeds. `--virtual-disc` skips that automatic prompt; the same menu command uses
the virtual workspace's hardware, closed HTTP transport and separate drive settings.

Read tests require an audio CD. Empty or absent drives do not prevent finishing the
other pages. Unsupported or inconclusive tests remain explicit. Detection uses the
existing cache, stream and C2 algorithms; rerunning tests preserves per-drive manual
choices. Published offset lookup uses the existing AccurateRip service, preserving
manual and calibrated corrections. It can run without a disc when the adapter can
read the drive's identity. A failed lookup never supplies a guessed correction.

Each connected drive can have a name used only by OpenAudioCopy. The model remains
visible. Names identify connections, not model families: two identical models have
separate records. Windows PnP instances and Linux device paths can describe a port
rather than a permanent physical unit; identify again after moving/replacing drives.
On macOS, IORegistry IDs are scoped to the boot session to avoid reusing a nickname
for a different unit after restart. Reconnecting or rebooting may require renaming.
Permanent serial-based identification is not claimed where the adapter lacks it.

The Drives page shows one drive at a time as a short form: its name, firmware
and whether a CD is in it, then EAC's three read features (Accurate stream, Audio
cache, C2 error information) with **Detect Read Features...**, and the read offset
correction with **Look Up Offset**. Why each feature was found as it was is behind
**Details...**. The drive list names a drive by its OAC name and model; the
connection path is added only to tell identical models apart, and is otherwise in
the list's tooltip. Review setup shows the same facts in titled sections.

**Open Tray** opens the selected drive, to tell it apart from others. **Close Tray**
reverses that action where the drive can; slim drives without a tray motor
cannot. These immediate hardware actions do not save settings. They use
the existing ownership locks and cannot interrupt extraction or playback. No audio
reads or LED commands are used to manufacture an identification signal. Trayless
or unsupported devices report the native command failure.

## Implementation

`application/setup` holds staged per-drive results, validates output/naming choices,
and publishes reviewed settings. The wizard uses the shared output and provider
editors. Discovery, testing, lookup, executable checks and saving run in `TaskRunner`;
Qt controls are read before starting a task. Closing waits for cancellation/cleanup.

Finish publishes the profile, measured capabilities, offsets and drive names with
`preferences.commit.save_group`. A write failure restores the previous files. Late
cancellation after a successful commit is reported as success. Settings modified
outside the wizard are rejected instead of overwritten. Unrelated preferences,
existing output presets and drive overrides remain intact. Encoder availability is
reported in the review; an unavailable encoder can be configured later without
blocking other setup. Detection/lookup snapshots are retained for review rather than
being saved on each button click.

The main-window drive label uses `devices.names.DriveNames`; hardware names used for
offset matching and extraction records remain unchanged. Applying settings to the
loaded drive keeps its discovered layout and unsaved album metadata.

Automated coverage includes the closed virtual workspace, identical-model names,
tray ownership, no-disc macOS identity, lookup/manual correction, detection/manual
choices, cancellation, save rollback and restart persistence. Physical tray behavior
and detection accuracy still require hardware validation.
