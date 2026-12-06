# CD-Text and disc identifiers

**Database → Get CD Information From → CD-TEXT** reads CD-Text, the disc's media
catalog number (MCN/UPC), and audio-track ISRCs. It uses the existing metadata
review: choose a language when several are present, select fields, then Apply.
Accepted values update the local disc record and go into ordinary naming, CUE
and encoder metadata. The command leaves the toolbar's selected online provider
unchanged and makes no network request.

Existing edits stay unchecked by default when they differ from the proposal. The
user reviews each code individually. When the CD-Text identifier conflicts with
its subchannel counterpart, OAC reports the conflict and proposes neither.
Songwriter and composer stay separate native fields, `LYRICIST` and `COMPOSER`.
EAC merges the two and loses information. Unsupported, unreadable, invalid and
absent information have separate outcomes. When one optional component fails,
OAC keeps the valid others. Cancellation or a media change aborts the operation,
and OAC accepts no partial data.

Optional metadata reads allow at most three attempts per field, eight seconds of
retries for one field, and sixty seconds for the operation. OAC checks these
limits between native commands. A command in flight must return before OAC can
release the drive. A successful command stays usable even if it returns after
the limit. The remaining fields report a time limit and do not report absence.
Existing metadata stays intact. The same limits apply to optional identifier
collection before CUE preparation.

## Responsibilities

- `core/disc_metadata/` validates and decodes bounded MMC responses. It keeps
  language blocks separate, checks pack CRCs, counts, sequence and track positions,
  and supports Latin-1, ASCII and MS-JIS. Invalid blocks cannot supply guessed text.
  Identifier syntax is shared with CUE input and output.
- Hardware sessions own serialization, cancellation and media checks. Linux uses
  SG_IO, Windows uses read-only CD-ROM class IOCTLs, and macOS uses the optical
  media IOCTLs. They return only raw CD-Text and validated identifier values.
- `application/disc_metadata.py` collects independent outcomes with bounded retries.
  `DiscMetadataProvider` projects them into the same review records as other sources.
- `application/disc_codes.py` can add the codes to a frozen output plan before
  audio extraction or standalone CUE export. The engine and repair dialog receive
  that final plan. Native tags stay intact. There is no codec-specific acquisition
  path.

The two CUE settings have different purposes. **Use CD-Text information in CUE
sheet generation** writes accepted titles, performers and composers. **Retrieve
UPC / ISRC codes in CUE sheet generation** reads codes before generating the
sheet and keeps existing values. Missing codes are normal. Acquisition problems
and conflicts produce warnings. See
[CUE output behavior](../output/DISC_METADATA_OUTPUT.md). **CUE sheet text
encoding** stores the sheet as UTF-8, UTF-8 with a byte order mark or ANSI. See
[the CUE format](../output/AUDIO_OUTPUT.md#cue-sheet-format).

## Reference behavior and limits

Wire-format references: [libburn's CD-Text description](https://dev.lovelyhq.com/libburnia/libburn/raw/branch/master/doc/cdtext.txt),
[cdrdao's encoder](https://github.com/cdrdao/cdrdao/blob/master/dao/CdTextEncoder.cc),
[libcdio's parser](https://github.com/libcdio/libcdio/blob/master/lib/driver/cdtext.c).
Native APIs: [Windows READ_Q_CHANNEL](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ni-ntddcdrm-ioctl_cdrom_read_q_channel),
[Apple optical client](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp),
and the installed macOS SDK declarations.

Windows CD-Text allocations follow the adapter's transfer-length alignment, as
[READ_TOC_EX validation](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L934-L937)
requires. That alignment is separate from the receive-buffer address alignment.
The adapter checks transfer bounds and requires all requested bytes before
removing allocation padding. Shared framing, header consistency and pack
validation still operate on the unpadded response.

Apple's lower driver maps both absent identifier validity and some command failures
to `NotFound`. OAC reports that case as inconclusive and does not claim absence.
Real drive and firmware behavior still needs physical validation on all platforms.
OAC does not recover raw R-W lead-in data or interpolate damaged text.

## Offline exercise

Help → Virtual CD drive supplies valid CD-Text and identifiers for every album,
including CD Extra. Additional scenarios provide English/French blocks, no metadata,
damaged CD-Text, conflicting identifiers, unsupported operations and read failures.
Frozen authored responses live in `demo/data`. The production parser and services
read them through the ordinary hardware session. Regenerate only authored fixture
bytes with `scripts/generate_demo_disc_metadata.py`. Parser conformance fixtures
and independent CRC expectations are separate from these integration records.

Tests cover native request/response formats, parsing, review and library saves,
cancellation/media changes, and CATALOG/ISRC propagation into WAV CUEs, FLAC and MP3.

## CD-Text files and languages

**Database → Get CD Information From → .CDT File…** imports a CD-Text pack file
for the loaded disc, including a virtual disc. Each language appears as a separate
choice in the ordinary metadata review. A `.CDT` file contains track numbers and
text but no disc fingerprint. Before applying it, check that it belongs to the
loaded album. The library saves only the accepted native metadata.

**Database → Export CD Information To → .CDT File** exports the current disc
metadata. Choose the language and character set, review the fields, and save.
CD-Text has one value per field. For repeated native values, select which value
to export. The native lists stay unchanged. The preview lists fields that the
format cannot retain, including artwork. Export creates one language block.

The reader accepts raw 18-byte packs, an exact MMC response with its four-byte
header, and the Sony variant with a final null byte. File imports reject corrupt
or incomplete blocks. Hardware reads can still recover a valid language block
when a different block is damaged. Both use the shared pack validation and text
decoder.

All standard language codes have names. The character set is a separate
choice. OAC supports Latin-1, ASCII and MS-JIS. MS-JIS handles mixed ASCII,
half-width Kana and Kanji, including strings split across packs. Language
selection does not make unsupported characters encodable. Upstream
implementations disagree on the Korean and Mandarin character-set assignments,
so OAC rejects those character sets and does not guess. This character-set
support covers file import/export and disc-text reading. The physical writer
keeps its existing Latin-1 authoring limit.

CUE splitting and CD writing resolve `CDTEXTFILE` relative to the CUE's folder.
When the sidecar has several language blocks, the user chooses one. Explicit CUE
fields, including empty values, override the chosen sidecar. Splitting then
applies its usual precedence between CUE metadata and embedded file tags. A
missing or damaged sidecar stops preparation before OAC creates any output.
Generated split CUEs contain the resolved metadata and do not depend on the
original sidecar. TAO correction keeps the complete sidecar, including every
language block. See [TAO images](../writing/TAO_IMAGES.md).

The `.CDT` tests include frozen independently authored packs and a Japanese pack
sequence produced by compiled libburn encoder functions. The libburn sequence
checks exact bytes, CRCs, continuation positions and terminators, so the tests do
not rely only on an OAC encode/decode round trip.
`tests/disc_metadata/test_cdt.py` records the source revision details with the
fixture.
