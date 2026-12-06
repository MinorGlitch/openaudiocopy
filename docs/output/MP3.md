# MP3 encoding and decoding

MP3 uses the same output plans, frozen metadata, durable queue, cancellation,
publication and cleanup as FLAC. Add an MP3 preset in Compression Options →
Output Presets. CBR selects 64 to 320 kbps and ABR 32 to 320 kbps; VBR selects
quality 0 to 9, with 0 the highest. Each preset may use the bundled LAME
executable or a selected absolute path to LAME 3.100 or newer. LAME omits its
timing header at CBR 32 to 56 kbps with stereo 44.1 kHz, so OAC rejects these
combinations before reading. OAC freezes the executable's version and SHA-256
before admitting the task to the queue. Shell command templates are not part of
the native settings model.

The preset also has the options of EAC's LAME page:

- **Output mode**: Stereo, Joint Stereo (the default), Dual Channel or Force
  Mono. Force Mono mixes the CD's channels down (`-a`); OAC reads and plays the
  mono file as two equal channels.
- **Quality**: LAME's `-q`, from 0 (best, slowest) to 9 (fastest); 3 is LAME's
  default. It sets how hard LAME works on each frame and does not set the file
  size. OAC does not use EAC's LAME DLL names (Normal, Low, High, Voice
  Quality), because the LAME program has no such presets.
- **Maximum VBR bitrate** (`-B`), for VBR and ABR. OAC refuses an average
  bitrate above the maximum, since LAME would lower it.
- **Insert CRC checksum** (`-p`).
- **Write Xing VBR header on VBR encoding** is always ticked and cannot be
  turned off. The header holds the encoder delay and padding that keep the
  file gapless and let OAC check its length. **Copy as command-line encoder…**
  can write without it, and OAC then does not check the file, as with any
  command-line encoder.

Only options that differ from LAME's own defaults appear on the command line.
Because the controls set them, OAC refuses `-m`, `-a`, `-q`, `-h`, `-f`, `-p`
and `-B` as additional options. EAC profile import does not carry EAC's LAME
DLL page over.

## Boundaries

- `encoding/mp3.py`: typed LAME arguments, executable resolution and validation.
- `core/tagging/id3.py`: ID3v2.2, v2.3 and v2.4 tags and ID3v1.0/v1.1 tails, as bytes.
- `encoding/id3.py`: native metadata as ID3 frames, written as the ID3 Tag page sets,
  then read back with Mutagen; bounded reads and representability checks.
- `audiofiles/mp3.py`: MPEG frame accounting, LAME CRCs, delay/padding and addressed
  streaming through the bundled independent mpg123 decoder.
- `core/models/codec.py`: measured validation independent of drive verification.
- `vendor/mp3-runtime`: pinned LAME 4.0 and mpg123 1.33.7 sources, native builds,
  licenses and a small decoder process. There is no .NET or system codec dependency.

The shared CD-format file reader admits only MPEG-1 Layer III at 44.1 kHz; a
mono file decodes as two equal channels. Input must have a supported
Xing/LAME-style delay/padding tag (LAME, Lavf or Lavc). The reader refuses a
file without a trustworthy gapless extent and does not guess its duration.
Decoding does not resample. MP3 is lossy, so decoding it to WAV or FLAC cannot
restore the original samples.

The original LAME frontend writes standard files with encoder delay and end
padding. OAC passes 44.1 kHz explicitly so that LAME does not change the sample
rate at low bitrates. The invocation applies no ReplayGain scaling. The
independent mpg123 helper removes encoded delay/padding, supports exact
sample-addressed ranges, streams bounded PCM blocks and stops with the ordinary
process-tree cancellation. Full-file validation checks every MPEG frame,
declared byte/frame counts, LAME tag/audio CRCs, decoded length, bitrate mode
and expected metadata. Addressed reads decode and discard the preceding audio
in bounded blocks. This costs more than a codec seek. It keeps the same bit
reservoir and synthesis history as a full decode, including integer rounding.
The user can still cancel while OAC decodes that prefix.
Malformed/truncated streams fail before publication. These checks validate the
encoded MP3; they cannot show that it equals the original PCM.

## Metadata

**Compression Options → ID3 Tag** sets how OAC tags MP3 files, as EAC's page
does, with OAC's own core writer. Defaults: ID3v2.3 with UTF-16 text, no
ID3v1, no padding, track numbers as xx/xx, the cover in the tag.

- **Write ID3 V1 tags**, with **V1.1** keeping the track number in the last two
  bytes of the comment: 128 bytes at the end of the file, Latin-1, values
  longer than a field end with "..", as in EAC.
- **Write ID3 V2 tags, using a padding of N kB**, in the chosen version:
  - **ID3v2.3**, read by nearly every player, Windows included;
  - **ID3v2.4**, which keeps repeated values apart and allows UTF-8;
  - **ID3v2.2**, for old players: three-letter frames, and a picture only in
    JPEG, PNG, GIF or BMP.
  EAC has one box that switches from 2.3 to 2.4; OAC offers all three.
- **Text encoding**: UTF-16; Latin-1 with UTF-16 for any field Latin-1 cannot
  hold, so no character is lost, where EAC writes "?"; or UTF-8 (v2.4 only;
  other versions then use UTF-16 for such fields).
- **Repeated values in ID3v2.2/2.3**. These versions have no standard way to
  hold two artists, for example. **Keep apart** (the default) separates the
  values with a null, as Mutagen and many taggers read them; some players,
  Windows among them, show only the first. **Join with /** gives one text every
  player shows. ID3v2.4 always keeps them apart.
- With **Use track format xx/xx**, TRCK holds the number and the total;
  otherwise the total is a `TRACKTOTAL` user frame. TPOS always holds disc
  number and total when both are known.
- **Unsynchronisation** unsynchronises ID3v2.2/v2.3 tags as a whole and
  ID3v2.4 frames one by one. Many players, Windows Media Player among them,
  then cannot read the tags, as EAC warns.
- **Add cover image to ID3V2 tag**, together with each preset's **Embed cover
  artwork**.
- **Write cover image into extraction folder** writes the front cover into the
  album folder under the **naming scheme** (album fields or a fixed name such
  as `folder`), with the image's own extension, for every extraction, WAV
  included. An existing file of that name is kept, with a warning.

Besides the native fields, OAC writes EAC's other frames: `TLEN` (length),
`MCDI` (the CD's table of contents, as a drive returns it), and `TENC`, which is
"OpenAudioCopy (version)", or EAC's own text with EAC log compatibility on.
Artwork keeps its original bytes. Artwork descriptions must be unique, as ID3
picture descriptions identify frames.

OAC reads every tag back with Mutagen before encoding and after writing; a
value the chosen version would change fails with a representability message. Unknown
imported ID3 frames and comment language or description information produce
explicit conversion warnings. Only empty descriptions and OAC's exact numbered
descriptions (`Comment 0002` through `Comment 0256`) are exempt for English
comments. CUE files refer to MP3 output using `FILE ... MP3`.

**Compression Options → Comment** sets the comment of every extracted file, in
any format, and the command line's `%comment%`, as EAC's "Construction of the
ID3 Tag comment field on extraction": the main screen's comment, "Track N",
"CRC : " and the copied track's CRC, "freedbID : " and the disc's freedb ID, or
your own text.

A command-line encoder writing `.mp3` can add an ID3 tag after encoding with
**Add ID3 tag**, using these settings. EAC profile import carries the ID3 Tag
page over. It leaves out EAC's comment choice, because how EAC stores that
choice is not established.

**Tools → Edit Tags and Filenames** writes MP3 tags with the same writer and
field mapping. An edited file keeps its own ID3v2 version (2.2, 2.3 or 2.4) and
every frame the edit does not touch; edited fields use the ID3 Tag page's text
encoding, repeated-values choice, track format, padding and unsynchronisation.
A file without an ID3v2 tag gets one in the page's version. See
[file tagging](../tools/FILE_TAGGING.md).

## Validation and recovery

`EncodingSnapshot.validation` and `OutputFileResult.validation` distinguish
`Identical PCM` from `Lossy audio validated`. The latter contains the actual
decoded PCM digest, sample count, encoder delay and padding. An output result's
existing `digest` is the rendered PCM supplied to the encoder; its `validation`
contains the independently decoded output measurement. Receipts label these
separately. Original Test/Copy CRCs, AccurateRip and CTDB remain source-read
results, with an explicit note in logs containing lossy outputs.

The queue stores validation before preparing publication. A restart can finish
a prepared commit without re-encoding and keeps the same validation results.
CTDB repair binds each encoded output to its queue task and fills the permanent
repair record and job manifest from that task's saved validation before
replacing files. This also runs after restart. After an interruption while
either staged record was being updated, a retry keeps the validation results
and leaves the original read results unchanged. Conversion opens originals
read-only; the shared consumer cleanup removes retained PCM. Tests terminate child processes at preparation, link and
completion boundaries and then resume using the ordinary queue.

## References and checks

- [LAME usage](https://lame.sourceforge.io/using.php), pinned source `USAGE`,
  `frontend/parse.c` and `libmp3lame/VbrTag.c` for modes, frame counts, CRCs and
  delay/padding.
- [mpg123 API](https://www.mpg123.de/api/) and pinned `mpg123.h` for gapless,
  sample seeking and PCM output.
- [Mutagen ID3](https://mutagen.readthedocs.io/en/latest/user/id3.html) for
  reading tags of every version, multi-value text and APIC identity.

Independent FFmpeg decoding checks length and sample alignment with a bounded
rounding tolerance; codec fixtures also cover damage, exact range reads, repeated
metadata, mixed outputs, UI profile saving, CUE reimport and offline virtual
verification. macOS and Linux runtime checks are available locally. The
repository's MSVC CI job builds and runs the Windows code; cross-platform type
checking alone does not count as a Windows check.

In milestone validation, the full macOS suite passed 3,553 tests before the verifier
fixes; 500 affected encoding/conversion/splitting/playback tests and 40 settings
and import tests passed after them. Linux passed 442 initial affected tests and
82 final MP3/playback tests with the rebuilt decoder. Ruff, formatting, Pyrefly
(including Windows target), five wheel builds and the clean installed-wheel
smoke test passed. Two independent verifier reviews found and rechecked the
addressed-decoding, low-CBR preflight, comparison picker and receipt wording fixes.
The reviews reported no remaining reproducible findings within that scope.
