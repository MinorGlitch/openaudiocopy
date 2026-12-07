# Read commands

Every drive made since the late 1990s reads audio with MMC's READ CD. Older
drives needed other commands, and EAC lets the user choose one per drive in
**Drive Options → Drive → Drive read command**, or find it with **Autodetect
read command now**. OpenAudioCopy offers the same choices.

## The methods

A choice in the list stands for one or more exact commands, called methods
in the code (`core/models/read_command.py`). The command bytes are built in
`devices/hardware/read_commands.py`.

| Choice | Method | Command |
| --- | --- | --- |
| MMC 1 | `mmc-1` | READ CD, expected sector type CD-DA, user data only |
| MMC 2 | `mmc-2` | READ CD, any sector type, user data only |
| MMC 3 | `mmc-3` | READ CD, CD-DA, sync, header, user data and EDC/ECC |
| MMC 4 | `mmc-4` | READ CD, any sector type, the whole sector |
| MMC | | MMC 1 to 4 |
| Read10 | `read-10` | READ(10) in the drive's present block mode |
| Density | `density-1` to `density-3` | MODE SELECT to 2352-byte blocks, then READ(10) |
| D8 | `d8` | Vendor READ CDDA, 12 bytes, count in bytes 6 to 9 |
| D4 1 | `d4-10` | Vendor D4, 10 bytes, count in bytes 7 and 8 |
| D4 2 | `d4-12` | Vendor D4, 12 bytes, count in bytes 6 to 9 |
| D4 | | D4 1 and D4 2 |
| D5 | `d5` | Vendor D5, 10 bytes, count in bytes 7 and 8 |

Each method reads 2352-byte audio sectors. Only READ CD returns C2 error
pointers, so a drive set to another method reads without them. READ CD also
has an MSF form, READ CD MSF, used at the disc's edges as described in
[Overreading](OVERREADING.md). The other methods carry the address as a 32-bit
two's-complement block number, as EAC sends them.

Density asks the drive for its block mode with MODE SENSE(10), trying the
pages 0x0D, 0x01, 0x0E and 0x23 in turn, switches to 2352-byte blocks with
MODE SELECT(10), and reads with READ(10). The three forms choose the audio
density code differently: a code above 127 becomes 0x82, the codes 0 to 6
become 0x04, 0x00 or 0x82, and other codes stay. The drive's former block mode
is put back when the method changes and when the drive is closed.

**Big Endian** swaps the two bytes of every sample, and **Swap channels**
exchanges the left and right samples of each frame, with the C2 flags moved
alongside. Both are for drives that return audio in another layout.

## Choosing and detecting

The choice and the detected method are per-drive settings (`drive/read/command`
and `drive/read/method`). A single command is used as chosen. Autodetect and
the grouped choices MMC, Density and D4 use the detected method when it
belongs to the choice, otherwise the choice's first method; Autodetect then
reads with MMC 1 (`chosen_method`).

**Autodetect read command now** (`devices/hardware/detection/read_method.py`)
reads 27 sectors at the start of the first audio track of at least 2000
sectors, and again 300 sectors later. The first method that returns audio
which is not all silence is the result. If every method returns only silence
there, the first one that read at all is taken. EAC probes in the same way.
Its window lists each method's result, and Apply shows the result in the list
as EAC does; OK saves it.

The standard methods are tried first: MMC 1 to 4, Read10 and Density. Vendor
methods follow only when **Allow vendor read commands** is ticked, in the
order D4 1, D4 2, D5, D8. A vendor opcode can mean something else to another
maker's drive; cdparanoia's sources record a 12-byte D8 hanging NEC drives
that expect D4, so D4 comes first. EAC's own autodetect starts with D8 and
never tries D4 or D5.

## Vendor commands per system

| Path | MMC 1 | MMC 2–4 | Read10 | Density | Vendor |
| --- | --- | --- | --- | --- | --- |
| Linux | yes | yes | yes | yes, on a read-write handle | yes, through a root helper |
| Windows | yes, class driver raw read | yes, SCSI pass-through | yes | yes | yes, pass-through |
| macOS direct | yes | yes | yes | no | yes |
| macOS ioctl | yes | yes | no | no | no |

Linux lets an ordinary user send only standard MMC commands. The vendor reads
need CAP_SYS_RAWIO, so `devices/hardware/linux/vendor_channel.py` starts
`vendor_helper.py` through pkexec when the first vendor read is sent. The
desktop's polkit agent asks for an administrator password once per run: every
drive session shares the helper, which serves that one drive until
OpenAudioCopy ends, so OpenAudioCopy does not restart either. The helper opens
the drive for each command and closes it after, so the disc can still be
ejected. The helper uses only the standard library, checks that the device
node is the requested optical drive, accepts only the D4, D5 and D8 reads,
reads data in and never out, and bounds each transfer. pkexec runs the
helper from where OpenAudioCopy is installed, so a package that installs it
elsewhere should install its own polkit action for it. The Flatpak sandbox
cannot run pkexec, and vendor reads report that there.

The kernel accepts MODE SELECT only on a handle opened for writing, so Density
opens a second, read-write handle when it first changes the block mode. The
desktop session's device access normally allows that without extra rights.

## Detect Read Features and the lead-out

With vendor commands allowed, Detect Read Features also tries D8 past the
lead-out when the drive's own command cannot read there. A drive that reads
the lead-out only with D8 then reports Overread as found, and the detection
saves D8 as its lead-out method (`[edges] lead_out_method` in the drive's
capability file). While vendor commands stay allowed, a rip reads past the
lead-out with D8 and everything else with the drive's own method.

## EAC profiles

An imported EAC drive record brings its Drive read command, saved as the
choice's place in EAC's list, and its Big Endian and Swap channels boxes. EAC
starts with CD-Text Read capable drive cleared and few users tick it, so only
a ticked box is imported; a cleared one leaves OpenAudioCopy's default, which
reads CD-Text.
