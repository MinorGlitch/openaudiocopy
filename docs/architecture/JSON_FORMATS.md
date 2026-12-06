# Native JSON formats

Native documents identify their `format` and `version`. Reports also identify the
OpenAudioCopy build in `writer`, including when a human-readable extraction log uses
its optional EAC header. Editable disc projects and noise profiles have no writer
metadata. Version metadata does not select a decoder. Readers validate and consume
the current fields directly. There are no migrations or field aliases.

The examples below are abbreviated shapes and cannot be imported as fixtures.
Empty objects stand for omitted records, arrays are shortened, and `...` stands
for example data. The common header is shown once here and left out of the
examples:

```json
{
  "format": "openaudiocopy-extraction",
  "version": 1,
  "writer": {"name": "OpenAudioCopy", "version": "0.1.0"}
}
```

Reports below include this header with their listed format name. Disc projects
and noise profiles include only `format` and `version`. Internal database
payloads and external provider fixtures are separate formats without these
headers.

Timestamps use ISO 8601 with a timezone. Sample ranges use `start` and exclusive
`end` in stereo frames unless a field explicitly names another unit. SHA-256
values are hexadecimal strings. PCM digest CRCs keep their hexadecimal display
form. AccurateRip and CTDB checksum records keep integer checksum values.
Writers can omit collections with no rows and optional values that were not
measured. Omission never means verification succeeded or that an unmeasured
value is zero. Writers keep measured zeroes and false values. Required nullable
fields, such as an unfinished pass digest, remain explicit.

## Drive detection

Format: `openaudiocopy-drive-detection`.

```json
{
  "completed_at": "2026-01-01T12:00:00+00:00",
  "summary": {
    "drive": "Example drive",
    "cache_clearing": "verified",
    "sample_positioning": "consistent",
    "c2_support": "yes"
  },
  "settings": {"accurate_stream": null, "caches_audio": null, "use_c2": false},
  "strategy": {
    "cache_rule": {"method": "displace", "eviction_sectors": 512, "read_ahead_sectors": 32, "max_read_sectors": 27},
    "cache_rule_origin": "measured",
    "use_c2": false,
    "notes": ["Measured cache clearing of 32 sectors raised to the 512-sector minimum for reading"]
  },
  "identity": {},
  "media_fingerprint": "...",
  "detector_version": 5,
  "measurements": {
    "cache": {},
    "accurate_stream": {},
    "c2_support": {},
    "selectable_speeds": {"rates": [1765, 2823, 4234], "detail": ""}
  }
}
```

The terminal can display just `summary`. Cache clearing is `verified`,
`not_required`, `assumed` or `unproven`. `assumed` means the cache test was
inconclusive and automatic settings use the assumed 512-sector rule for cache
clearing. `unproven` means no rule is available. `c2_support` reports whether
the drive returns C2 pointers. It says nothing about how well they mark errors.
`use_c2` in `settings` is the user's choice to read with them.
`accurate_stream` and `caches_audio` are `null` while the user leaves those
boxes as detection set them. `strategy` shows what the results and settings
pass to reading: the cache rule, whether that rule was `measured`, a
`user_choice` or `assumed`, the C2 choice and the strategy notes. OAC computes
`strategy` without adapter guarantees. A measured rule raised to the 512-sector
floor, and the assumed rule, appear only in `strategy`. The cache rule,
observation counts and the cache test's compared read times (`timings`) remain
in `measurements`. `selectable_speeds` lists the read rates in kB/s that the
drive confirmed, lowest first. `detail` says when probing ended early. The value
is `null` when the drive's speed could not be set or read back. The application
saves configuration as CFG. This JSON is a diagnostic report.

## Extraction

Format: `openaudiocopy-extraction`.

An album folder holds one `openaudiocopy-album` document, named like the
folder's log with `.json`. Its `rips` list has one extraction document per rip
of that folder, in the order they were published. Readers find an extraction in
it by `plan.job_id`.

```json
{"format": "openaudiocopy-album", "version": 1, "rips": [{"plan": {"job_id": "..."}, "result": {}}]}
```

One extraction document:

```json
{
  "plan": {
    "job_id": "...",
    "drive": {},
    "layout": {},
    "settings": {},
    "tracks": [{"number": 1, "title": "First Light", "audio": {}, "performer": "", "composer": "", "tags": []}],
    "output": {},
    "operation": "Test & Copy"
  },
  "pcm": {"sample_rate": 44100, "channels": 2, "sample_format": "s16le"},
  "result": {
    "phase": "Completed",
    "details": {
      "started_at": "...",
      "completed_at": "...",
      "writer_version": "0.1.0",
      "drive": {},
      "layout": {},
      "settings": {},
      "output_mode": "tracks",
      "normalization": {},
      "trim_silence": false
    },
    "tracks": [],
    "file_passes": [{"file": {"filename": "01.wav", "spans": []}, "kind": "Test", "status": "Complete", "digest": {}}],
    "outputs": [],
    "ctdb": []
  }
}
```

The explicit plan contains requested reading settings, metadata, output mappings
and processing choices. It does not copy naming templates, UI preferences, queue
identifiers or internal work estimates. Each completed or interrupted run records
its own actual settings and file mappings. The plan and the run repeat a few
fields on purpose, so any difference between the requested and the actual
settings is directly visible.

Checksum records sharing the exact range, purpose, run, source and PCM definition
store those fields once, with a `values` array of algorithm/value pairs. Different
coverage, completeness, zero-sample policies or provenance never share a group.
Every original checksum can be reconstructed from the group without inference.

```json
{
  "track_number": 1,
  "purpose": "test",
  "origin": "openaudiocopy",
  "run_id": "...:test",
  "coverage": {"disc_toc": "...", "start_frame": 0, "frame_count": 44100, "read_offset_frames": 0, "processing": "none", "complete": true},
  "presence": "recorded",
  "zero_samples": "include",
  "pcm_format": "s16le-stereo-44100",
  "values": [
    {"algorithm": "crc32-iso-hdlc", "value": "12345678"},
    {"algorithm": "sha256", "value": "..."}
  ]
}
```

The document keeps the original Test and Copy results, missing ranges and
output validation. Each track records its `comparison`. In a Test & Copy, each
track also records `test_copy_differences`. Each entry is one run of 20-sector
blocks of the disc whose Test and Copy audio differ. It holds the `start` and
`end` source frames, `first_sector` and `last_sector`, and `files`. `files`
lists each file that holds the run, with the `second` at which the run begins:

```json
{"start": 223440, "end": 235200, "first_sector": 380, "last_sector": 399, "files": [{"filename": "01 - First Light.wav", "second": 1}]}
```

The result's `warnings` lists every warning of the run, each wording once. A
CUE sheet's warnings appear there only when the run wrote that sheet. Each pass
also records:

- `omitted_ranges`, the unavailable output frames left out of the file when
  missing samples are not filled with silence;
- `position_failures`, the source frames of commands that returned audio from
  another position;
- `length_error`, which is `Missing samples`, `Too many samples` or null.

The result also lists:

- `output_errors`, each `path` that could not be written or validated, with its
  `message`;
- `logs`, one entry per report written, in the order of its log. Each entry
  holds the log's `path` and the `output` it describes, `wav` or a preset
  identifier. Reports of one folder share a path;
- `unappendable_logs`, the existing logs that were not UTF-16 text. Each of
  them got a numbered log beside it.

See [extraction logs](../extraction/EXTRACTION_LOGS.md). The plan and the run's
details list `output_sets`. Each entry pairs an `output`, `wav` or a preset
identifier, with its `folder` relative to the chosen output folder. That
`folder` is empty for the chosen folder itself. Each preset document records its
`folder` template, which is null for the album folder. See
[Output folders](../output/AUDIO_OUTPUT.md#output-folders).

The writer omits `recovery` only for the empty, not-run recovery record. Any
other recovery record holds `status`, `read_commands`, `read_errors`,
`nonfresh_reads`, `c2_marked_frames`, `reread_ranges`, `suspicious_ranges`,
`out_of_step_ranges` and `displaced_reads`. `out_of_step_ranges` is suspicious
audio that stayed out of step with the audio before it. The log reports it as a
timing problem. All ranges are source disc frames before sample correction.
Each `displaced_reads` entry holds a reread block's `source` range and
`displacements`, one signed frame distance per reread that returned audio from
another position.

A damaged stretch is a run of neighbouring reread blocks. A pass has
`skipped_turns` when at least three rereads of a damaged stretch were displaced
by whole turns of the disc. Each entry holds the `source` range from the first
to the last block with such a read, the number of such `reads` and the distinct
signed `turns`.

A pass whose commands were aligned on a drive without accurate stream has
`alignment` in its recovery record. For any other pass, `alignment` is null.
`alignment` holds `shifted_reads` with `minimum_shift_frames` and
`maximum_shift_frames`, `unmatched_reads`, `incomplete_reads` and
`synchronisations`. Each synchronisation holds:

- `sector`, the sector at which a position was taken;
- `trial_offsets` in frames, with null for a trial that was not found;
- `offset_frames`, the mean of the trial offsets;
- `source`, where the position came from.

`source` is one of:

- `trial_reads`, trial reads made in this pass;
- `earlier_audio`, when the audio an earlier pass delivered up to that sector
  gave the position without trials;
- `earlier_position`, when the pass reused the position an earlier pass took for
  the same sectors, with that pass's trial distances.

Repair publication adds a separate `repair` document and leaves the original
result as written. An initial manifest has `result: null`.

## Saved-rip verification

Format: `openaudiocopy-verification`.

```json
{
  "checked_at": "...",
  "layout": {"starts": [0, 15000], "lead_out": 30000},
  "files": [{"name": "01.wav", "sha256": "...", "frames": 8820000}],
  "cue_sha256": null,
  "tracks": [{"number": 1, "digest": {}, "accuraterip": {}}],
  "ctdb": {}
}
```

AccurateRip and CTDB share explicit JSON writers across extraction, saved-rip
verification and repair. They select recorded fields from the domain results and
omit unused arrays and unmeasured optional values.
Extraction CTDB results add a read-pass `kind`. Saved-rip repair keeps the original
report and adds its publication result and a complete verification report under
`repair.after`.

## Repair

Format: `openaudiocopy-repair`.

```json
{
  "recorded_at": "...",
  "status": "Prepared",
  "source_pcm_sha256": "...",
  "repair": {"entry_id": 42, "confidence": 5, "offset_frames": 0, "original_crc32": 0, "repaired_crc32": 1, "recovery_sha256": "...", "corrections": [{"word": 2000, "xor_value": 1}]},
  "changed_frame_ranges": [{"start": 1000, "end": 1001}],
  "source_missing_ranges": [],
  "outputs": [],
  "cue_sheets": [],
  "playlists": [],
  "verification": {"ctdb": {}, "accuraterip": {}}
}
```

Verification uses the same CTDB and AccurateRip result structures as other
reports. The CTDB result records the validated repair reference and lookup hash.
The writer omits its scalar zero-offset CRC, because repair validation need not
measure that alignment. The match records the validated CRC and offset.
AccurateRip is `Not run` when it was not rechecked. Omitted track verification
arrays make no claim about individual track checks. Fixed explanatory prose
belongs in the human-readable log. `Prepared` describes the recorded preparation
event only. It does not mean a new drive pass or a completed publication. The
publication journal records publication.

## CUE splitting

Format: `openaudiocopy-cue-split`.

```json
{
  "cue": {"path": "album.cue", "sha256": "..."},
  "mode": "With Gaps",
  "metadata_preference": "embedded",
  "private_report_paths": true,
  "metadata": {"album": {}, "tags": [], "tracks": []},
  "sources": [{"name": "album.wav", "path": "album.wav", "digest": {}}],
  "layout": {
    "sources": [],
    "output": {},
    "files": [{"filename": "01.wav", "pieces": []}]
  },
  "presets": [],
  "warnings": [],
  "result": {}
}
```

The report records resolved metadata and the output mapping once. Per-file
input slices refer to the output by its filename. Source `name` is the CUE
reference. `path` is the resolved file location. The two can differ. Filesystem
inode and device identities stay in private runtime state. Source PCM hashes,
CUE hashes, processing and output validation remain in the report.

## Encoding and conversion

Format: `openaudiocopy-encoding`.

```json
{
  "tasks": [{
    "identifier": "...",
    "source": {"path": "01.wav", "digest": {}},
    "destination": "01.flac",
    "codec": "flac",
    "status": "Complete",
    "done_frames": 8820000,
    "attempts": 1,
    "validation": {},
    "settings": {"audio": {}, "write_tags": true, "embed_cover": true, "replay_gain": "off", "deemphasis": false},
    "encoder": {"executable": "flac", "version": "...", "sha256": "...", "bundled": true}
  }]
}
```

`source` records the input path and PCM digest, plus the file hash for saved-file
inputs and processing when applied. `settings` contains codec, audio and tagging
choices. `encoder` identifies the executable actually used. Tags, artwork hashes,
pre-emphasis ranges, warnings, errors, loudness and validation appear when present.
Queue ownership, filesystem identities, batch IDs and CUE dependencies remain in
the private database. Path privacy applies throughout the report.

## Disc project

Format: `openaudiocopy-disc-project`.

```json
{
  "disc": {"tracks": [], "title": "Example album", "performer": "", "composer": "", "catalog": "", "prefix": []},
  "sources": [{"path": "01.wav", "identity": [1, 2, 3, 4]}]
}
```

Track records retain explicit audio slices, indices, pregaps, postgaps, text, codes
and flags. Source identities let OAC detect changed input files in an editable
project.

## CD copy receipt

Format: `openaudiocopy-cd-copy`.

```json
{
  "source_device": "...",
  "source_media": "...",
  "source_toc": "...",
  "image": "album/Audio image.wav",
  "image_sha256": "...",
  "project_sha256": "...",
  "warnings": [],
  "read_problems": ["Track 02: 3 suspicious positions, the first at 0:41"],
  "metadata_summary": ["CD-Text: Read."]
}
```

The receipt does not store the project path, because the project is
`copy.oacdisc` next to the receipt. It stores the image path because extraction
naming and subdirectories can vary. Both hashes and the bounds check on the
relative image path remain necessary. `read_problems` lists what was wrong with
the source read: suspicious positions, read errors, database mismatches, assumed
gaps and approximate indices. The copy window asks before writing an image with
any read problems, and asks again after a restart. `warnings` are notices that
need no decision. `metadata_summary` says which disc information was read.

## Disc writing

Format: `openaudiocopy-disc-write`.

```json
{
  "started_at": "...",
  "project": {},
  "options": {},
  "media": {},
  "read_correction": 6,
  "verification_scope": "Program-area PCM and TOC. Physical lead-in, lead-out, CD-Text and subchannel codes are not read back by this comparison.",
  "copy_source": {
    "read_problems": ["Track 02: 3 suspicious positions, the first at 0:41"],
    "warnings": [],
    "read_problems_accepted": true
  },
  "dropped_edge_frames": {},
  "recorder_diagnostics": [],
  "write_speed": {"selected_kbps": 2822, "measured_kbps": 1764},
  "result": {}
}
```

`dropped_edge_frames` records how many sample frames the write correction
pushed off each end of the disc, and whether they were digital silence. OAC
writes it before using the recorder. `recorder_diagnostics` holds what the
recorder reported during the burn, including refused commands with their sense
data. `result.notes` holds remarks that are not warnings.

The verification result counts the frames it could not compare at each end, in
`uncompared_leading_frames` and `uncompared_trailing_frames`. A read or write
correction puts those frames out of reach. Its `comparison` is the first read of
the disc. `reread_sectors` counts the sectors read again where that read
differed. `still_differing_frames` counts the frames that differed on every
read, and is null when nothing was read again. `write_speed` holds the selected
speed and the speed measured over the Writing stage, in kB/s. A selected speed
of 0 means the recorder's default. `write_speed` is absent when the write was
too short to measure.

`copy_source` is present only when a CD copy is written. OAC saves it with the
first report, before using the recorder. Read-back compares the burn with the
copy image only, so `copy_source` keeps the `read_problems` and `warnings` of
the copy's receipt. `read_problems_accepted` is true when the user chose
**Write anyway** for those problems. Without that choice, OAC does not write a
copy with read problems. The value is false when the read had none.

## Write-offset calibration

Format: `openaudiocopy-write-offset-test`.

```json
{
  "pattern": "eac-offset-cd",
  "test_id": "...",
  "recorder": {},
  "options": null,
  "result": null
}
```

Calibration uses the same `HardwareIdentity`, `WriteOptions` and `WriteResult`
structures as writing. `recorder` identifies the hardware. The common `writer`
field identifies the software. Null `options` and `result` mean the test disc
has not been burnt. The disc is EAC's offset test CD. OAC generates its audio on
demand and keeps no audio file.

## Noise profile

Format: `openaudiocopy-noise-profile`.

```json
{
  "sample_rate": 44100,
  "window_frames": 4096,
  "window": "hann-symmetric",
  "scale": "normalized-pcm-magnitude",
  "left": [0.001, 0.002],
  "right": [0.001, 0.002]
}
```

Each full channel has 2,049 values. The arrays above are shortened.

## Internal records and external fixtures

Typed internal values use one `RecordCodec` implementation:

```json
{"record": "qualified.ClassName", "fields": {}}
```

Its scalar wrappers are `{"enum":"qualified.Enum","value":"..."}`,
`{"path":"/..."}`, `{"bytes":"base64"}` and `{"asset":"sha256"}`.

Repair publication freezes one manifest that holds its repair document once.
It derives both output documents from that snapshot:

```json
{"report":"...","manifest":"...","output_tasks":[],"template":{"repair":{}}}
```

The other small purpose-specific payloads have these shapes:

| Purpose | Abbreviated shape |
| --- | --- |
| Import transport | `{"metadata":{},"tracks":[],"lead_out":30000,"tags":[],"checksums":[],"identifiers":[],"artwork":[]}` |
| Import completion | `{"count":1,"notes":[{"field":"...","message":"..."}]}` |
| Loudness cache | `{"complete_stream":true,"deemphasis":"50/15us","frames":44100,"peak":0.8,"energies":"base64"}` |
| Pre-emphasis tag | `[[0,44100,"present"],[44100,88200,"absent"]]` |
| Native writer protocol | `{"protocol":1,"command":"discover"}` |
| Native writer event | `{"event":"result","value":[]}` |
| Publication journal | `{"complete":false,"items":[]}` |
| Demo response manifest | `{"pcm_sha256":"...","responses":[]}` |
| Disc codes | `{"catalog":"5901234123457","isrcs":{"1":"GBABC2600001"}}` |
| MusicBrainz response | `{"id":"...","releases":[]}` |
| AccurateRip metadata | `{"Artist":"...","Album":"...","tracks":[]}` |
| Cover-art response | `{"images":[{"id":"1","front":true,"types":["Front"],"comment":"..."}]}` |
| Demo pressings | `{"quick":{"file":"quick.pressings.bin","sha256":"...","offsets":[47,-113]}}` |

Provider response fixtures retain the providers' shapes. Build manifests, vendor
provenance and regression vectors are not application report formats.

## Complete-document size check

The November 4, 2026 review compared pretty-printed UTF-8 JSON before and after
this reporting change, using the same prepared CTDB repair, WAV-to-FLAC
conversion, drive findings and 2,049-bin stereo noise profile. The samples
were complete documents, longer than the abbreviated examples above. The
documents hold measured durations, so their sizes can differ by a few bytes
between runs.

| Sample | Before, bytes | After, bytes | Reduction |
| --- | ---: | ---: | ---: |
| Encoding | 2,159 | 1,507 | 30.2% |
| Prepared repair | 2,237 | 1,959 | 12.4% |
| Drive detection | 1,847 | 1,833 | 0.8% |
| Noise profile | 45,362 | 45,291 | 0.2% |

The detection document mostly gained concrete field names and kept every
reading. Noise spectra are payload and remain intact. None of the reductions
comes from hiding read results, declaring missing measurements successful or
removing reference hashes. Source reads, output validation and database matches
remain distinct.
