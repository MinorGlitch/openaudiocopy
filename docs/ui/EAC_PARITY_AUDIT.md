# EAC parity audit

Update of 29 October. [Drive-speed control](../drives/SPEED.md) connects speed
selection, bounded spin-up and recovery slowdown with native commands,
read-back and restoration. This supersedes the earlier missing-implementation
finding below. Physical drive validation remains pending.

Reviewed 28 October 2026 against the current OpenAudioCopy working tree, version
0.1.0. This checkout contains substantial uncommitted work, so a commit ID would
not describe the application reviewed here.

Update of 28 October. Bounded [disc-edge reading](../drives/OVERREADING.md)
now implements the overread preference, native commands and explicit coverage
policy. The overreading implementation gaps below describe the earlier audit
snapshot. Negative subchannel gap discovery and physical validation remain
separate limitations.

OpenAudioCopy has a substantial extraction implementation. Secure and burst
reading, Test & Copy, AccurateRip, CTDB verification and repair, track/image/CUE
output, FLAC, metadata, playback and several audio tools are connected. The main
obstacle to claiming dependable CD-archiving parity is physical-drive validation.
There are also identifiable implementation gaps, especially overreading, speed
control, disc metadata and additional encoders.

The local validation run also found 14 failing tests. Those failures need
triage before release work proceeds. The results and the focused rerun are
recorded below.

This audit uses EAC 1.8 as the comparison version, including its bundled CTDB
plugin. The official download page still lists 1.8. The audit separates the
essential CD-archiving workflow from EAC's additional tools. Completing the first group
would support an archiving-parity claim within a tested hardware range. An
unqualified feature-parity claim also requires resolving the additional-tools
table.

## How to read the tables

- **Implemented:** connected code and automated coverage exist. Physical-drive
  acceptance remains required where the feature reads a CD.
- **Partial:** a useful implementation exists, with a specific missing capability.
- **Missing:** the relevant operation has no connected implementation.
- **Unvalidated:** code exists, but the required result has not been checked on a real system.
- **P0:** required before claiming dependable archiving parity.
- **P1:** needed to complete the ordinary extraction, metadata and output workflow.
- **P2:** additional EAC tools or compatibility choices. These remain part of a
  literal feature-parity claim, even if scheduled after the archiving work.

Statuses describe the behavior checked in this review. They are not
percentages of completion. A menu item or saved preference alone does not count
as implementation.

## Extraction, drives and disc layout

EAC comparison sources: [extraction technology][eac-reading],
[features][eac-features], [extraction and offset FAQ][eac-faq].

| Area | Current OpenAudioCopy behavior | Work needed and completion condition | Priority |
| --- | --- | --- | --- |
| Current regression failures | **Failing local checks.** The complete run passed 3,431 tests and failed 14. Failures involved human-log text, Qt queue refresh after database closure, and dialog height during recovery. | Resolve the disagreement between log formatting and tests, reproduce and fix queue/dialog lifetime handling, and stabilize the recovery layout. Require a green complete run plus native platform checks. The focused rerun passed all selected encoding cases, so their full-suite failures need an order/lifetime investigation. | P0 |
| Physical CD reading | **Unvalidated.** Native macOS, Windows and Linux adapters implement discovery, full TOC, CDDA transfers, media identity and transfer limits. [Hardware interfaces](../architecture/HARDWARE.md), [platform code](../../src/openaudiocopy/devices/hardware/), [native-buffer tests](../../tests/hardware/test_platform_integration.py). | Run the same discs and drives through OAC and EAC on Windows. Validate macOS/Linux separately. Record exact PCM, TOC, byte order, permissions, unplug/reinsert behavior and cancellation. Publish a tested drive/OS matrix. The present hardware docs explicitly defer this work. | P0 |
| Secure recovery and jitter correction | **Partial, hardware unvalidated.** Independent-read comparison, rounds of rereads with a vote per stereo frame, C2 exclusion from the vote and a continuity check against the preceding audio exist. The reader aligns reads from drives without accurate stream to known audio, as Exact Audio Copy 1.8 does, with guard sectors, a position from trial reads and continuation between track passes. This alignment has run only against the virtual drive and never against a physical drive that shifts its reads. [Reader](../../src/openaudiocopy/core/extraction/secure/), [policy and limits](../extraction/SECURE_EXTRACTION.md), [reader tests](../../tests/secure_reading/). | Compare clean and damaged discs on several drive families. Record wrong audio delivered as confirmed, correct audio reported as suspicious, suspicious intervals and extraction time. Require exact known PCM for confirmed test cases and accurate reporting of suspicious positions. Keep adversarial virtual tests alongside physical results. | P0 |
| Cache detection and defeating cached reads | **Implemented, hardware unvalidated.** Timing experiments and bounded displacement configure a per-drive strategy. Manual assumptions are stored separately. [Detection](../../src/openaudiocopy/devices/hardware/detection/), [displacement](../../src/openaudiocopy/devices/hardware/cache.py), [tests](../../tests/hardware/test_cache_integration.py). | Establish cache and read-ahead behavior on real drives, including USB bridges and C2 read paths. Check short discs and boundary reads where no displacement window fits. Show that an accepted reread obtains new data under the chosen strategy. | P0 |
| C2 reliability | **Implemented, hardware unvalidated.** Native C2 formats, probing and PCM comparison are present. Strategy disables automatic C2 use when its error reporting is unproven or its cache behavior is inconclusive. [Strategy](../../src/openaudiocopy/devices/hardware/detection/strategy.py), [native C2 tests](../../tests/hardware/detection/test_native_c2.py). | Test reliable, unreliable and unsupported C2 devices against independent PCM. Confirm rejection of flagged samples, correct pointer positions and safe behavior when the probe is inconclusive. | P0 |
| Drive offsets | **Implemented.** Published lookup, manual correction and multi-disc calibration feed the common sample reader. [Offset workflow](../verification/ONLINE_VERIFICATION.md), [calibration tests](../../tests/offsets/test_calibration.py). | Corroborate correction sign and boundary behavior with actual drives and unrelated reference discs. Include positive, negative and zero offsets, conflicting database entries and changed firmware. | P0 |
| Lead-in/lead-out overreading | **Implemented.** Detect Read Features tests whether the drive reads into the lead-in and lead-out and sets the Overread box. Reads then cover the samples a read offset moves past the disc's ends. [Overreading](../drives/OVERREADING.md), [drive detection](../drives/DETECTION.md). | Confirm the edge samples on drives that can and cannot overread, for both correction signs. | P0 |
| Speed selection and recovery slowdown | **Implemented.** Supported speeds are enumerated, chosen from a dropdown, applied to the drive and reduced after read errors, as described in [Drive speed](../drives/SPEED.md). | Confirm the applied speed on more drives. | P1 |
| Burst, Fast and Paranoid modes | **Implemented.** All four of EAC's modes are connected through [reading settings](../../src/openaudiocopy/ui/reading_settings.py). See [Read modes](../extraction/SECURE_EXTRACTION.md#read-modes). On one USB drive with accurate stream, Fast (three tracks) and Paranoid (three tracks) gave the Copy CRCs of an EAC log of the same disc. | Validate Burst on hardware. Run Fast on a drive without accurate stream, where its alignment actually shifts reads. | P2 |
| Test, Copy, Test & Copy | **Implemented.** Separate passes, CRCs, coverage and verification outcomes are retained. [Behavior](../extraction/TEST_COPY.md), [job code](../../src/openaudiocopy/core/jobs/), [integration tests](../../tests/core/test_test_copy.py). | Compare complete track/image passes against EAC on physical discs. Include a failed second pass and cache-sensitive drives. Require independent pass identity and preservation of the original results after repair. | P0 |
| Gap and index discovery | **Implemented, platform coverage partial.** A/B/C search and selectable accuracy exist. macOS supplies A. Windows/Linux provide B/C command paths. [Disc layout](../extraction/DISC_LAYOUT.md), [layout code](../../src/openaudiocopy/core/layout/), [workflow tests](../../tests/test_layout_workflow.py). | Validate actual pregaps and higher indices using authored/reference discs. Exercise stale Q positions and method fallback. Determine whether additional macOS access is needed for drives that reject A. Keep unsupported method results explicit. | P0 |
| Hidden first-track audio | **Partial.** Nonnegative-LBA HTOA can be discovered, read and retained in images or appropriate gap arrangements. Negative lead-in probing is absent. [Layout limits](../extraction/DISC_LAYOUT.md), [output planning](../../src/openaudiocopy/core/planning/output.py). | Verify known HTOA discs and output arrangements against exact expected intervals. Implement supported negative-address reads together with overreading if required by the intended drive range. Never infer a missing pregap as zero. | P0 |
| Multisession and mixed-mode discs | **Partial.** Session boundaries and data-track exclusion are implemented. AccurateRip rejects several unusual layouts whose verification conventions are unresolved. [Layout](../extraction/DISC_LAYOUT.md), [TOC decoder](../../src/openaudiocopy/devices/hardware/toc.py). | Test physical CD Extra, leading-data, interleaved and multiple-audio-session discs. Record extraction support separately from database verification. Add verification conventions only with independent reference cases. Full data-disc imaging is not established as an EAC parity requirement. | P1 |
| Gap-silence testing | **Implemented.** Full-gap stereo measurement and selected-gap listening work through ordinary services. [Analysis](../../src/openaudiocopy/core/analysis/gaps.py), [workflow](../extraction/GAP_SILENCE.md), [virtual tests](../../tests/demo/test_gap_silence_demo.py). | Validate physical intervals and audible playback. Fix the stale sentence in `DISC_LAYOUT.md` that still calls this unimplemented. | P1 |
| Range, index and catalog extraction | **Implemented.** Selected ranges, per-index output and timed catalog clips use the shared reader/output pipeline. [Ranges](../extraction/RANGE_EXTRACTION.md), [catalog](../extraction/CATALOG_EXTRACTION.md), [selection planner](../../src/openaudiocopy/core/planning/selection.py). | Check endpoints, gaps, offsets and fades against authored physical media. Document these commands in the public manual, which currently concentrates on whole tracks and images. | P1 |
| Error positions and listening | **Implemented.** Suspicious and reread intervals map to saved-output audition. OAC publishes audio with suspicious positions, so it can be auditioned. [Playback behavior](../tools/PLAYBACK.md), [playback code](../../src/openaudiocopy/playback/). | Test exact region-to-output mapping and audible playback on every supported OS. | P1 |
| Eject and drive convenience controls | **Missing.** The current eject action clears the loaded disc. The UI marks physical ejection as unavailable. [Drive widget](../../src/openaudiocopy/ui/widgets/drive.py), [controller](../../src/openaudiocopy/ui/controller.py). | Implement eject/load and selected post-extraction actions through the normal device interface. Test ownership handoff, busy drives, removal and virtual behavior. | P1 |

## Verification, files and metadata

EAC comparison sources: [AccurateRip][eac-ar], [release history][eac-news],
[compression FAQ][eac-faq], [CTDB plugin documentation][ctdb-plugin]. The release
history matters here: EAC 1.7 removed freedb and added AccurateRip metadata. Its
older general feature list alone would produce the wrong provider backlog.

| Area | Current OpenAudioCopy behavior | Work needed and completion condition | Priority |
| --- | --- | --- | --- |
| AccurateRip v1/v2 verification | **Implemented.** Fixed-correction checksums, online/cache lookup, confidence handling and coverage checks exist. Arithmetic fixtures cover fixed expectations and independent calculations. [Matcher](../../src/openaudiocopy/core/verification/accuraterip/matching.py), [fixture coverage](../../tests/fixtures/accuraterip/README.md). | Validate actual rips and public database records across ordinary CDs and supported mixed-mode layouts. Require the expected v1/v2 results, first/last-track windows and correct absent/unavailable/mismatch outcomes. Additional cross-pressing search is a separate improvement unless an EAC 1.8 baseline establishes it as necessary. | P0 |
| AccurateRip submission | **Not possible.** AccurateRip accepts results only from EAC and dBpoweramp through its licensed library, and its format is unpublished. EAC's window says so and points to CTDB submission. [Dialog](../../src/openaudiocopy/ui/workflows/accuraterip.py), [research](../verification/SUBMISSIONS_RESEARCH.md). | Only an agreement with AccurateRip's owner would change this. | — |
| CTDB verification | **Implemented.** Complete-disc verification, per-pass reporting and difference analysis exist. [Verifier](../../src/openaudiocopy/core/verification/ctdb/), [fixed regression vectors](../../tests/fixtures/ctdb/README.md). | Validate real full-disc extractions with the bundled EAC plugin as a comparison. Check HTOA, alternate offsets, missing edges and server failures. This audit does not treat partial-track CTDB verification as a parity gap, because the documented EAC plugin processes whole-disc rips. | P0 |
| CTDB submission | **Implemented.** Whole-disc rips are confirmed or offered as new entries as EAC's CTDB plugin does, with an optional review before sending. [Submission](../verification/CTDB.md#submission). | Confirm live acceptance by the public server with a real rip. | P1 |
| CTDB repair | **Implemented; additional capability.** Corrected PCM must satisfy CRC and syndrome checks. Output replacement keeps the original Test/Copy results. [Repair](../verification/CTDB_REPAIR.md), [repair vectors](../../tests/fixtures/ctdb/repair/README.md), [restart tests](../../tests/encoding/test_repair_restart.py). | Validate repairs using independent real-disc references and output interruption cases. EAC's plugin documentation establishes verification/submission, so this audit does not assume that OAC must duplicate an EAC in-app repair command. | P1 |
| WAV, FLAC and saved-file validation | **Implemented.** Bundled reference FLAC, tag/artwork read-back and decoded PCM comparison are connected. [Adapter](../../src/openaudiocopy/encoding/flac.py), [codec tests](../../tests/encoding/test_codec.py). | Finish native Windows runtime/package testing and physical end-to-end extraction. Verify produced files with independent players/decoders and large albums, low disk space and interrupted output. | P0 |
| Additional encoders | **Partial.** FLAC is the only connected codec adapter. MP3 settings import/save, but cannot encode. [Adapter selection](../../src/openaudiocopy/encoding/adapter.py), [encoding requirements](../output/ENCODING.md). | Implement MP3 first, including tags, artwork, delay/padding and cancellation. Ogg/WMA or an external-encoder facility are needed for the wider EAC feature set. Each codec needs format-appropriate validation; lossy output requires different checks from FLAC. | P1 |
| Multiple outputs and queue recovery | **Implemented for supported codecs.** Multiple presets, bounded workers, retained PCM and persistent resume exist. Terminated-process tests cover publication and repair replacement. [Queue](../../src/openaudiocopy/encoding/queue.py), [restart tests](../../tests/encoding/test_restart.py), [batch recovery](../../tests/encoding/test_restart_batches.py). | Add the additional codecs to enable the common FLAC-plus-MP3 workflow. Run interruption tests on Windows and common external filesystems. Update stale website instructions and queue screenshots. | P1 |
| CUE and image output | **Implemented for audio.** The CUE writer serializes gap arrangements, indices, flags and supplied metadata in EAC 1.8's layout of all four writers, with real file names and a choice of UTF-8 or ANSI. Fixed fixtures cover noncompliant CUE output and frozen virtual-disc sheets cover all four. [Format](../output/AUDIO_OUTPUT.md#cue-sheet-format), [planner](../../src/openaudiocopy/core/planning/cue.py), [writer](../../src/openaudiocopy/outputs/cue.py), [fixtures](../../tests/fixtures/cue/README.md). | Round-trip authored discs through independent consumers. Validate preserved gaps, indices, PRE/DCP flags and identifiers. Physical CD-Text/ISRC/catalog acquisition remains separate work below. | P0 |
| Disc CD-Text, catalog number and ISRC reading | **Missing/partial.** CUE/library models can retain supplied identifiers, and TOC flags are decoded. `get_cdtext` is unavailable. The examined native interface has no CD-Text or ADR2/3 identifier-acquisition workflow. [Menus](../../src/openaudiocopy/ui/menus.py), [subchannel decoder](../../src/openaudiocopy/core/layout/subchannel.py), [CUE writer](../../src/openaudiocopy/outputs/cue.py). | Add actual disc reads, validation and metadata review. Use authored discs with known strings/identifiers. Distinguish disc-read values from manually entered or online-provider values. | P1 |
| Metadata, covers and search | **Partial.** MusicBrainz exact-disc lookup, Cover Art Archive and local library are connected. AccurateRip metadata, CTDB and GD3 entries are unavailable. Get Lyrics searches LRCLIB track by track ([lyrics](../metadata/METADATA.md#lyrics)). Approximate/text search has no connected provider workflow. [Providers](../../src/openaudiocopy/metadata/providers.py), [metadata design](../metadata/METADATA.md), [provider tests](../../tests/metadata/test_providers.py). | Provide a project contact for MusicBrainz, then add free provider coverage and reviewable fallback search. Test editions, compilations, multi-disc releases and unavailable services. AccurateRip/CTDB metadata are the relevant EAC 1.8 gaps. GD3 is a separate paid-provider compatibility choice, and this plan requires no purchase. | P1 |
| Metadata batch operations and exports | **Partial.** Clipboard operations, local editing, batch lookup, text/CSV/CDT exports and EAC's DB Text exports work. DB Text File and Export Whole Database To → DB Text File use the Database Options export line with all 20 of EAC's listed tokens, in EAC's UTF-16/CRLF form. CDPLAYER.INI import and export, current disc and whole database, follow EAC ([CDPLAYER.INI](../metadata/METADATA.md#cdplayerini)). [Export lines](../../src/openaudiocopy/library/export_lines.py), [Database Options](../metadata/METADATA.md#export), [tests](../../tests/library/test_export_lines.py). | Compare the CDPLAYER.INI disc key with a file written by Windows or EAC. | P2 |
| Submit CD Information | **Implemented.** Alt+U sends the CD information to the selected provider, enabled only for GNUDB and MusicBrainz. GNUDB gets EAC's checks and question, then a UTF-8 xmcd record as a new record or the next revision of GNUDB's own, refused when nothing changed. MusicBrainz opens its disc ID attach page. EAC 1.8's own providers take no submissions. [Workflow](../../src/openaudiocopy/ui/workflows/submit_metadata.py), [GNUDB record](../../src/openaudiocopy/external/gnudb/submission.py), [Submit CD Information](../metadata/METADATA.md#submit-cd-information), [tests](../../tests/metadata/test_gnudb_submission.py). | Register OAC with GNUDB and put a developer contact address in its hello string before release. Make one real GNUDB submission with a disc the user owns. | P2 |
| Database Options and proxy | **Implemented.** F12 opens EAC's three-page sheet: Metadata Provider with per-provider options dialogs, Proxy and Export. Every web request goes through one transport that uses the saved HTTP proxy with Basic authentication, CONNECT for HTTPS, and a session-only password prompt. By decision, OAC saves the password as plain text. [Proxy](../../src/openaudiocopy/external/proxy.py), [Database Options](../metadata/METADATA.md#database-options), [proxy tests](../../tests/external/test_proxy.py), [lookup tests](../../tests/metadata/test_proxy_lookup.py). | Check a real authenticating proxy and corporate HTTPS interception. SOCKS, NTLM/Negotiate and TLS to the proxy are unsupported. Decide whether to move the password to the platform keychain. | P2 |
| Profiles, local library and filenames | **Implemented with deliberate import limits.** Native CFG/SQLite, staged EAC import, repeated metadata and portable filename planning exist. OAC does not execute legacy executable templates. [Persistence](../architecture/PERSISTENCE.md), [naming](../../src/openaudiocopy/core/planning/naming.py), [import tests](../../tests/test_import_services.py). | Test representative EAC 1.8 profiles/databases from consenting users, large libraries, Unicode and Windows paths. Publish the supported import fields. Unsupported executable templates need an explicit migration path when more encoders arrive. This audit does not assume that extraction parity needs EAC-format export. | P1 |
| Extraction logs and checksums | **Implemented with native measurement semantics.** EAC-style ordering, Test/Copy, AccurateRip, CTDB, UTF-16LE and log checksum support exist. Optional EAC-header compatibility is separate from default OAC attribution. [Reporting](../extraction/EXTRACTION_LOGS.md), [log tests](../../tests/outputs/test_eac_log_bytes.py), [checksum vectors](../../tests/outputs/fixtures/log_checksum/README.md). | Compare logs from the physical test matrix, including failed/cancelled reads and repairs. Validate the actual consumers/checkers users need. OAC reread-work percentages must keep their documented meaning. A matching header does not establish matching extraction behavior. | P0 |

## Additional EAC tools and delivery

These features affect a broad feature-parity claim. They should not postpone the
physical extraction work above. EAC comparison sources: [features][eac-features],
[editor][eac-editor], [FAQ][eac-faq], [release history][eac-news] and
[distribution][eac-download].

| Area | Current OpenAudioCopy behavior | Work needed and completion condition | Priority |
| --- | --- | --- | --- |
| Playback and range preview | **Implemented, physical/audio validation incomplete.** Shared playback serves CD ranges, saved files and audition. A muted macOS sink check is recorded. [Playback](../tools/PLAYBACK.md), [tests](../../tests/playback/). | Exercise audible output on Windows, macOS and desktop Linux with real CDs, seeking, device changes and extraction handoff. | P1 |
| WAV comparison and CUE splitting | **Implemented.** WAV/FLAC comparison, offset analysis and gap/index splitting exist. [Comparison](../tools/AUDIO_COMPARISON.md), [splitting](../tools/CUE_SPLITTING.md), [tests](../../tests/splitting/). | Add public instructions and interoperability cases for existing EAC image/CUE collections. Check noncompliant CUEs, encodings, metadata and exact output PCM. | P1 |
| Normalization, silence trimming and catalog fades | **Implemented.** Source checksums and processed-output checksums are distinguished. [Normalization](../output/NORMALIZATION.md), [trimming](../extraction/SILENCE_TRIMMING.md), [catalog tests](../../tests/core/test_catalog_extraction.py). | Document the controls and their effect on saved audio. Preserve independent reference tests and verify settings in installed builds. Correct stale generic claims that DSP is disconnected. | P1 |
| General WAV editor and glitch removal | **Implemented.** Process WAV opens OAC's editor with selection, undo, saving and EAC's processing operations. Glitch removal works on a copy. [Audio editor](../editor/AUDIO_EDITOR.md), [reference](../editor/REFERENCE.md). | EAC's CUE Sheet and Display menus and some readouts remain. See the parity review. | P2 |
| Recording and loop recording | Implemented through Qt input, a bounded history and a separate file writer. [Recording](../tools/RECORDING.md). | Physical input and OS permission validation remain. CD-format processing uses existing editor/encoder services. Recording keeps native formats in WAV. | Hardware validation |
| CD writing, copying and writer calibration | Implemented for supported audio layouts through shared extraction and writing services. Retained copy images, disc swaps, independent reader/writer corrections and per-drive calibration are connected. [Writing](../writing/CD_WRITING.md), [copying/calibration](../writing/COPYING_AND_CALIBRATION.md). | Physical validation remains. Mixed-mode/multisession copying and native writing of a non-silent negative prefix are unsupported. TAO-gap removal remains separate. | Hardware validation |
| Standalone compression/decompression | **Implemented.** Compress WAVs and Decompress convert files through the shared encoders and decoders. [File conversion](../tools/FILE_CONVERSION.md). | None beyond the parity review's items. | P2 |
| Keyboard shortcuts | **Implemented.** The main window uses the keys as they work in EAC where they differ from its menu text, keeps the keys only its menus print, and lets a key win over a menu letter as EAC does. Every command of the main window, WAV editor and CD Layout Editor can be given keys on OAC Options → Shortcuts, with defaults for each system. [Keyboard shortcuts](KEYBOARD_SHORTCUTS.md), [catalog](../../src/openaudiocopy/core/shortcuts/), [tests](../../tests/test_shortcut_settings.py). | Try the defaults on macOS and on GNOME and KDE, where the desktop may take Alt+F7. | P2 |
| ID3 editing and tag-based renaming | **Implemented in part.** Edit Tags and Filenames edits tags and renames files in batches. [File tagging](../tools/FILE_TAGGING.md). | EAC's single-file ID3 Tag Editor, including ID3v1, has no counterpart. | P2 |
| ACM/DLL encoders and plugin compatibility | **Missing.** OAC uses typed native adapters. [Encoding boundary](../../src/openaudiocopy/encoding/adapter.py). | Decide whether legacy Windows interfaces are in scope. Equivalent encoder/provider functionality can serve users without binary plugin compatibility, but any parity statement must identify that limit. | P2 |
| AcoustID and translations | **Missing in OpenAudioCopy.** EAC distributes an optional AcoustID plugin and translations. OAC's UI uses embedded English strings. The audit found no connected fingerprint-submission or translation workflow. [UI sources](../../src/openaudiocopy/ui/). | Add translation infrastructure and localized testing. Implement optional fingerprint submission if included in the product scope. These do not replace extraction validation. | P2 |
| Installable releases | **Partial.** Four workspace packages, clean-wheel checks and a three-OS CI configuration exist. Standalone installers and public package records are absent. [Build config](../../pyproject.toml), [package check](../../scripts/check_package.py), [CI](../../.github/workflows/ci.yml). | Build normal-user packages and test install, launch, upgrade and uninstall on clean supported systems. Include runtimes, icons and licenses. Publish real hashes and download records. Record actual CI runs. A workflow file alone does not count as a pass. Signing/notarization needs a separate cost decision. | P0 |
| Public manual and in-app help | **Partial.** The website covers basic ripping, verification and profiles. Newer tools lack full user guides, and some instructions are stale. In-app Help still describes older limitations. [Help handler](../../src/openaudiocopy/ui/controller.py), website `src/content/docs/`. | Complete the missing task guides, refresh changed screenshots and link Help to the manual. Review instructions against the installed build on all supported platforms. | P1 |

## Documentation findings

Feature work has updated the docs unevenly. A search for "not implemented"
would misclassify several completed features. These are concrete mismatches found
while following the implementation paths.

| Location | Finding | Disposition in this audit |
| --- | --- | --- |
| `docs/extraction/DISC_LAYOUT.md`, current limits | Calls gap-silence testing unimplemented. `application/gaps.py`, the F3 workflow and virtual tests are connected. | Corrected the stale claim and linked `docs/extraction/GAP_SILENCE.md`. |
| `docs/architecture/CORE.md`, output lifecycle | Says crash recovery is absent and retries are limited to the active queue. Encoding now has persistent resume and replacement journals. | Clarified encoding recovery and the remaining inability to resume incomplete optical reads. |
| `docs/verification/CTDB_REPAIR.md`, output replacement | Says restart recovery is unimplemented. `outputs/replacement.py` and restart tests cover interrupted replacement. | Updated that claim and linked the queue-recovery documentation. Repair eligibility/source lifetime before a queued repair is still described separately. |
| `README.md` and `docs/architecture/CORE.md` | Generic statements say DSP is disconnected/separate work, although normalization, trimming and fades exist. | Corrected these statements to name implemented processing. |
| Website `guide/output.mdx` and `troubleshooting/output.mdx` | Tell users to retry before closing the app and click Retry. Current queue UI uses Resume and persists unfinished encodings. | Corrected the prose. The older queue screenshot still needs recapture from the current app. |
| `src/openaudiocopy/ui/controller.py`, `_help` | Still says DSP is disconnected and describes hardware primarily as sequential extraction. | Listed for a focused help/manual update. This audit changed no application behavior. |
| `src/openaudiocopy/ui/workflows/__init__.py` | Module description says audio processing is deliberately unimplemented. | Listed for cleanup with the help update. |
| Public guide coverage | CTDB repair, playback/audition, gap testing, range/index/catalog extraction, comparison/splitting and processing controls lack complete dedicated procedures. | Add guides from current behavior and real virtual-album operations. Do not fill these with copied EAC procedures. |
| Historical validation paragraphs | Different docs retain milestone counts such as 618, 1,226 and 1,637 tests. Some packaging text still says three wheels where the current workspace builds four. | Treat dated counts as historical. Use a single current validation record and update obsolete packaging instructions during release preparation. |

The site now carries the requested sentence: **OpenAudioCopy is in active, early
development.** This supersedes the earlier instruction to omit development
status. Download records remain empty until actual packages are published.

## Recommended order

1. Establish the physical baseline. Use EAC 1.8 and OAC with matching offsets,
   gap arrangements and processing disabled. Include at least several materially
   different drives, an external USB path, clean discs, scratched discs, HTOA,
   higher indices and CD Extra. Preserve settings, firmware, logs and PCM hashes.
   Privately retain audio only where permitted. Public results can use hashes
   and authored test material.
2. Fix the faults that baseline reveals. Add overreading and speed control, then
   rerun affected discs. Measure both incorrect acceptance and unnecessary
   refusal. Compare complete sample ranges so ignored verification edges do not
   conceal missing audio.
3. Complete the everyday workflow. Prioritize disc metadata, MP3 plus FLAC output,
   free metadata fallback, submissions, hardware ejection and current help/docs.
4. Ship tested packages. Run native tests and installation checks on Windows,
   macOS and Linux. Validate process interruption, unavailable external volumes,
   Unicode paths and ordinary user permissions. Record support limits from results.
5. Resolve the P2 scope explicitly. Editing, recording and writing are the largest
   remaining tool projects. Until those decisions are implemented, describe the
   achieved scope as CD-extraction/archiving parity on the tested configurations.

For every new feature, follow this repository's virtual-disc requirement: exercise
it through the ordinary device/service interfaces with offline scenarios and
integration tests. Keep independently generated checksum/reference fixtures
separate from damaged virtual reads.

## Validation performed for this audit

Inspected the technical docs, command/settings availability, native interfaces,
reader and verification code, metadata/codec dispatch, queue recovery, output
reporting, test fixtures and CI/package definitions. This was a capability and
readiness audit. It did not review every source line for defects.

Local environment: macOS arm64, Python 3.14.6, PySide6/Qt 6.12.0, offscreen Qt.
`uv run python scripts/check.py` completed its lint, format and type checks,
then returned a failing pytest result:

| Check | Observed result |
| --- | --- |
| Ruff | Passed |
| Ruff formatting | Passed, 710 files checked in that run |
| Pyrefly | Zero errors. Its default severity setting hid 14 warnings |
| Full pytest run | **3,431 passed, 14 failed**, 248.60 seconds |
| Focused rerun of the affected test files/case | **26 passed, 2 failed**, 7.96 seconds |
| Website build and internal references | Passed, 23 pages and 1,338 references in the local build |

The failures break down as follows:

| Failure group | Result | Interpretation and next step |
| --- | --- | --- |
| Recovery log assertion, one failure | `tests/core/test_sample_slip_extraction.py::test_job_records_reconstruction_and_exact_audio` passes exact PCM and manifest assertions, then expects `Frames reconstructed from original fragments: 588` in the human log. | Reproduces in the focused run. The current reporting docs put detailed recovery counters in the manifest, so reconcile the test with that intended log format. This observed failure does not demonstrate wrong extracted PCM. |
| Queue lifetime, twelve failures | Qt reports `sqlite3.ProgrammingError: Cannot operate on a closed database` from `CompressionQueueDialog._refresh_tasks` through `EncodingQueue.interrupted_batches`. The errors appear during selected-output and silence-trimming tests. | All selected encoding cases pass in the focused rerun. Investigate a dialog timer surviving queue closure or test cleanup. This audit has not established the root cause or the production impact. Do not classify twelve separate codec failures from this shared exception. |
| Recovery dialog layout, one failure | `test_fast_recovery_transitions_survive_progress_throttling` observes heights 615 and 619 where one height is expected. | A height failure recurs in the focused run, under a different Copy parameter case. Check layout sizing and event ordering. The recorded job phase and recovery progress assertions preceding it pass. |

This audit did not cover physical media, an EAC Windows runtime comparison,
Windows CI execution or new installer testing. They remain explicit acceptance
work in the tables.

## EAC sources

Checked 28 October 2026. The older feature/FAQ pages include legacy
interfaces. The release history supplies the changes relevant to EAC 1.8.

- [Official release and distribution][eac-download]
- [Feature list][eac-features]
- [Extraction technology][eac-reading]
- [FAQ: extraction, offsets, encoders and utilities][eac-faq]
- [AccurateRip integration][eac-ar]
- [Release history and current metadata providers][eac-news]
- [Editor and glitch removal][eac-editor]
- [CUETools' documentation for its EAC plugin][ctdb-plugin]

[eac-download]: https://www.exactaudiocopy.de/download/
[eac-features]: https://www.exactaudiocopy.de/features-of-eac/
[eac-reading]: https://www.exactaudiocopy.de/extraction-technology/
[eac-faq]: https://www.exactaudiocopy.de/faq/
[eac-ar]: https://www.exactaudiocopy.de/accurate-rip/
[eac-news]: https://www.exactaudiocopy.de/whats-new/
[eac-editor]: https://www.exactaudiocopy.de/glitch-removal/
[ctdb-plugin]: https://cue.tools/wiki/CTDB_EAC_Plugin

