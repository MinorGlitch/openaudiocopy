# CD-Text and disc identifiers

**Database → Get CD Information From → CD-TEXT** reads CD-Text, the disc's media
catalog number (MCN/UPC), and audio-track ISRCs. It uses the existing metadata
review: choose a language when several are present, select fields, then Apply.
Accepted values update the local disc record and feed ordinary naming, CUE and
encoder metadata. The toolbar's selected online provider is unchanged. No network
request is involved.

Existing edits remain unchecked by default when they differ from the proposal.
Codes are reviewable individually. A conflict between the CD-Text identifier and
its subchannel counterpart is reported and neither is proposed. Songwriter and
composer remain separate native fields (`LYRICIST` and `COMPOSER`), avoiding EAC's
lossy conflation. Unsupported, unreadable, invalid and absent information have
separate outcomes; one optional component's failure does not erase valid others.
Cancellation or a media change aborts the operation without accepting partial data.

Optional metadata reads allow at most three attempts per field, eight seconds of
retries for one field, and sixty seconds for the operation. These limits are checked
between native commands: an in-flight command must return before the drive can be
released. A successful command remains usable even if it returns after the limit.
Remaining fields report a time limit, not absence, and existing metadata stays
intact. This also bounds optional identifier collection before CUE preparation.

## Responsibilities

- `core/disc_metadata/` validates and decodes bounded MMC responses. It keeps
  language blocks separate, checks pack CRCs, counts, sequence and track positions,
  and supports Latin-1, ASCII and MS-JIS. Invalid blocks cannot supply guessed text.
  Identifier syntax is shared with CUE input and output.
- Hardware sessions own serialization, cancellation and media checks. Linux uses
  SG_IO; Windows uses read-only CD-ROM class IOCTLs; macOS uses the optical media
  IOCTLs. These return raw CD-Text and validated identifier values, not UI records.
- `application/disc_metadata.py` collects independent outcomes with bounded retries.
  `DiscMetadataProvider` projects them into the same review records as other sources.
- `application/disc_codes.py` optionally enriches a frozen output plan before audio
  extraction or standalone CUE export. The engine and repair dialog receive that
  final plan. Native tags remain intact; no codec-specific acquisition path exists.

The two CUE settings have different purposes. **Use CD-Text information in CUE
sheet generation** writes accepted titles, performers and composers. **Retrieve
UPC / ISRC codes in CUE sheet generation** reads codes before generating the sheet,
without overwriting existing values. Missing codes are normal; acquisition problems
and conflicts produce warnings. See [CUE output behavior](DISC_METADATA_OUTPUT.md).
**CUE sheet text encoding** stores the sheet as UTF-8, UTF-8 with a byte order
mark or ANSI; see [the CUE format](AUDIO_OUTPUT.md#cue-sheet-format).

## Reference behavior and limits

Wire-format references: [libburn's CD-Text description](https://dev.lovelyhq.com/libburnia/libburn/raw/branch/master/doc/cdtext.txt),
[cdrdao's encoder](https://github.com/cdrdao/cdrdao/blob/master/dao/CdTextEncoder.cc),
[libcdio's parser](https://github.com/libcdio/libcdio/blob/master/lib/driver/cdtext.c).
Native APIs: [Windows READ_Q_CHANNEL](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ni-ntddcdrm-ioctl_cdrom_read_q_channel),
[Apple optical client](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp),
and the installed macOS SDK declarations.

Windows CD-Text allocations obey the adapter's transfer-length alignment, separately
from receive-buffer address alignment, as required by
[READ_TOC_EX validation](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L934-L937).
The adapter checks transfer bounds and requires all requested bytes before removing
allocation padding. Shared framing, header consistency and pack validation still
operate on the unpadded response.

Apple's lower driver maps both absent identifier validity and some command failures
to `NotFound`. OAC reports that case as inconclusive, rather than claiming absence.
Real drive and firmware behavior still needs physical validation on all platforms.
No raw R-W lead-in recovery or damaged-text interpolation is claimed.

## Offline exercise

Help → Virtual CD drive supplies valid CD-Text and identifiers for every album,
including CD Extra. Additional scenarios provide English/French blocks, no metadata,
damaged CD-Text, conflicting identifiers, unsupported operations and read failures.
Frozen authored responses live in `demo/data`; the production parser and services
read them through the ordinary hardware session. Regenerate only authored fixture
bytes with `scripts/generate_demo_disc_metadata.py`. Parser conformance fixtures
and independent CRC expectations are separate from these integration records.

Tests cover native request/response formats, parsing, review and library saves,
cancellation/media changes, and CATALOG/ISRC propagation into WAV CUEs, FLAC and MP3.

## CD-Text files and languages

**Database → Get CD Information From → .CDT File…** imports a CD-Text pack file
for the loaded disc, including a virtual disc. Each language appears as a separate
choice in the ordinary metadata review. A `.CDT` file contains track numbers and
text, not a disc fingerprint: review that it belongs to the loaded album before
applying it. Only the accepted native metadata is saved in the library.

**Database → Export CD Information To → .CDT File** exports the current disc
metadata. Choose the language and character set, review the fields, and save.
CD-Text has one value per field. For repeated native values, select which value
to export; the native lists remain unchanged. The preview lists fields that the
format cannot retain, including artwork. Export creates one language block.

The reader accepts raw 18-byte packs, an exact MMC response with its four-byte
header, and the Sony variant with a final null byte. File imports reject corrupt
or incomplete blocks. Hardware reads can still recover a valid language block
when a different block is damaged. Both use the shared pack validation and text
decoder.

All standard language codes have names. Character sets are a separate choice:
Latin-1, ASCII and MS-JIS are supported. MS-JIS handles mixed ASCII, half-width
Kana and Kanji, including strings split across packs. Language selection does not
make unsupported characters encodable. Korean and Mandarin character-set
assignments conflict between upstream implementations; they are rejected instead
of decoded speculatively. This extends file import/export and disc-text reading;
the physical writer retains its existing Latin-1 authoring limit.

CUE splitting and CD writing resolve `CDTEXTFILE` relative to the CUE's folder.
Multiple language blocks require a choice. Explicit CUE fields, including empty
values, override the chosen sidecar; splitting then applies its usual precedence
between CUE metadata and embedded file tags. A missing or damaged sidecar stops
preparation before any output is created. Generated split CUEs contain the resolved
metadata and do not depend on the original sidecar. TAO correction preserves the
complete sidecar, including every language block; see [TAO images](TAO_IMAGES.md).

The `.CDT` tests include frozen independently authored packs and a Japanese pack
sequence produced by compiled libburn encoder functions. The latter checks exact
bytes, CRCs, continuation positions and terminators, rather than relying only on
an OAC encode/decode round trip. Source revision details are recorded with the
fixture in `tests/disc_metadata/test_cdt.py`.
