# Configuration wizard

OAC → Configuration Wizard configures drives, output presets, metadata, verification,
filenames and the output directory. It opens on ordinary first launch until Finish
succeeds. When the beta notice is shown at startup, the wizard opens after the
user closes it. The notice appears on every launch, the virtual workspace's
included, until the user ticks Do not show again (`general/show_beta_notice`).
With `--virtual-disc` the wizard does not open automatically. In that mode the
same menu command uses the virtual workspace's hardware, closed HTTP transport and
separate drive settings.

The page after Welcome, **Data from EAC**, asks whether the user has EAC profiles
or an EAC CD database. **Import EAC Profile...** and **Import EAC Database...** run
the same workflows as OAC → Profiles → Import Profile... and Database → Import
Database... (`ui/persistence_controller.py`), with the wizard as their parent and a
result line on the page. Both file pickers, from the wizard or the menus, open in
EAC's data folder when `importing/eac/locations.py` finds it: `%APPDATA%\EAC` on
Windows, or `AppData/Roaming/EAC` inside the Wine prefix elsewhere. The profile
picker opens in its `Profiles` folder and the database picker selects `CDDB.sdf`. Their windows save as they close, before Finish and even
if the wizard is cancelled. An imported profile is added to the profile list and
is not loaded into the wizard's pages. In the virtual workspace the database goes
into the workspace's own library. A wizard built without the main window, as in
the setup tests, disables both buttons.

Read tests require an audio CD. The user can finish the other pages with an empty
or absent drive. The wizard shows unsupported and inconclusive tests as such.
Detection uses the existing cache, stream and C2 algorithms. Rerunning tests keeps
per-drive manual choices. Published offset lookup uses the existing AccurateRip
service and keeps manual and calibrated corrections. It can run without a disc
when the adapter can read the drive's identity. A failed lookup never supplies a
guessed correction.

Each connected drive can have a name used only by OpenAudioCopy. The model stays
visible. A name belongs to one connection, so two drives of the same model have
separate records. Windows PnP instances and Linux device paths can describe a port
and so do not follow a physical unit. Identify drives again after moving or
replacing them. On macOS, OAC scopes IORegistry IDs to the boot session so that a
restart cannot give a nickname to a different unit. After reconnecting or
rebooting, the user may have to rename a drive. Where the adapter cannot read a
serial number, OAC claims no permanent identity for the drive.

The Drives page shows one drive at a time as a short form. It gives the drive's
name, firmware and whether a CD is in it. Below them are EAC's three read features
(Accurate stream, Audio cache, C2 error information) with **Detect Read
Features...**, and the read offset correction with **Look Up Offset**.
**Details...** shows the evidence behind each feature result. The drive list names
a drive by its OAC name and model. It adds the connection path only to tell
identical models apart; otherwise the path is in the list's tooltip. Review setup
shows the same facts in titled sections.

**Open Tray** opens the selected drive so the user can tell it apart from others.
**Close Tray** closes it again on drives that can close their tray. Slim drives
without a tray motor cannot. These immediate hardware actions save no settings.
They use the existing ownership locks and cannot interrupt extraction or playback.
Tray movement is the only identification signal; OAC sends no audio reads or LED
commands for it. On trayless or unsupported devices the wizard reports the native
command failure.

## Implementation

`application/setup` holds staged per-drive results, validates output and naming
choices, and publishes reviewed settings. The wizard uses the shared output and
provider editors. Discovery, testing, lookup, executable checks and saving run in
`TaskRunner`. The wizard reads its Qt controls before it starts a task. Closing the
wizard waits for cancellation and cleanup.

Finish publishes the profile, measured capabilities, offsets and drive names with
`preferences.commit.save_group`. A write failure restores the previous files. If
the user cancels after a successful commit, the wizard reports success. If the
settings changed outside the wizard while it was open, Finish refuses to save and
asks the user to reopen the wizard. Finish leaves unrelated preferences, existing
output presets and drive overrides unchanged. The review reports encoder
availability. An unavailable encoder does not block the rest of setup and can be
configured later. The wizard keeps detection and lookup snapshots for the review
and saves them only at Finish.

The main-window drive label uses `devices.names.DriveNames`. Offset matching and
extraction records keep using the hardware names. Applying settings to the loaded
drive keeps its discovered layout and unsaved album metadata.

Automated coverage includes the closed virtual workspace, identical-model names,
tray ownership, no-disc macOS identity, lookup and manual correction, detection
and manual choices, cancellation, save rollback and restart persistence. Physical
tray behavior and detection accuracy still need testing on hardware.
