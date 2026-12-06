# Native JSON formats

Native documents identify their `format` and `version`. Reports also identify the
OpenAudioCopy build in `writer`, including when a human-readable extraction log uses
its optional EAC header. Editable disc projects and noise profiles have no writer
metadata. Version metadata does not select a decoder. Readers validate and consume
the current fields directly, without migrations or field aliases.

The examples below are abbreviated shapes, not importable fixtures. Empty objects
stand for omitted records, arrays are shortened, and `...` stands for example data.
The common header is shown separately to avoid repeating it in every example:

```json
{
  "format": "openaudiocopy-extraction",
  "version": 1,
  "writer": {"name": "OpenAudioCopy", "version": "0.1.0"}
}
```

Reports below include this header with their listed format name. Disc projects
and noise profiles include only `format` and `version`. Internal
database payloads and external provider fixtures are separate and do not acquire
these headers.

Timestamps use ISO 8601 with a timezone. Sample ranges use `start` and exclusive
`end` in stereo frames unless a field explicitly names another unit. SHA-256
values are hexadecimal strings. PCM digest CRCs retain their hexadecimal display
form; AccurateRip and CTDB checksum records retain integer checksum values.
Collections with no rows and optional values that were not measured can be omitted.
Omission never means verification succeeded or that an unmeasured value is zero.
Measured zeroes and false values are preserved. Required nullable fields, such as
an unfinished pass digest, remain explicit.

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
inconclusive and automatic settings clear with the assumed 512-sector rule;
`unproven` means no rule is available. `c2_support` reports whether the drive
returns C2 pointers, not how well they mark errors; `use_c2` in `settings` is
the user's choice to read with them. `accurate_stream` and `caches_audio` are
`null` while the user left those boxes as detection found them. `strategy` shows what the
results and settings hand to reading: the cache rule, whether it was `measured`,
a `user_choice` or `assumed`, the C2 choice and the strategy notes. It is
computed without adapter guarantees. A measured rule raised to the 512-sector
floor, and the assumed rule, appear only there. The cache rule,
observation counts and the cache test's compared read times (`timings`) remain
in `measurements`. `selectable_speeds` lists the read rates in kB/s that the
drive confirmed, lowest first; `detail` says when probing ended early, and the
value is `null` when the drive's speed could not be set or read back. The application saves configuration as CFG; this JSON is a
diagnostic report.

## Extraction

Format: `openaudiocopy-extraction`.

The file an album folder holds is an `openaudiocopy-album` document, named
like the folder's log with `.json`. Its `rips` list has one extraction
document per rip of that folder, in the order they were published; an
extraction is found in it by `plan.job_id`.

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
its own actual settings and file mappings. The small duplication between the
requested plan and actual run is deliberate, so differences remain directly visible.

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

Original Test/Copy results, missing ranges and output validation
are preserved. Each track records its `comparison` and, in a Test & Copy,
`test_copy_differences`: each run of 20-sector blocks of the disc whose Test
and Copy audio differ, as `start` and `end` source frames, `first_sector` and
`last_sector`, and `files`, each file that holds it with the `second` it
begins at:

```json
{"start": 223440, "end": 235200, "first_sector": 380, "last_sector": 399, "files": [{"filename": "01 - First Light.wav", "second": 1}]}
```

The result's `warnings` list every warning of the run, each wording once; a
CUE sheet's warnings appear there only when the run wrote that sheet. Each pass also records `omitted_ranges` (unavailable output
frames left out of the file when missing samples are not filled with silence),
`position_failures` (source frames of commands that returned audio from another
position) and `length_error` (`Missing samples`, `Too many samples` or null).
The result lists `output_errors`, each a `path` that could not be written or
validated with its `message`; `logs`, each report written, in the order of its
log, with the log's `path` and the `output` it describes (`wav` or a preset
identifier), where reports of one folder share a path; and `unappendable_logs`,
existing logs that were not UTF-16 text and so got a numbered log beside them.
See [extraction logs](EXTRACTION_LOGS.md). The plan and the run's details list
`output_sets`, each `output` (`wav` or a preset identifier) with its `folder`
relative to the chosen output folder, empty for the folder itself; each preset
document records its `folder` template, null for the album folder
([Output folders](AUDIO_OUTPUT.md#output-folders)). `recovery` is omitted only for the empty, not-run recovery record.
Other recovery records hold `status`, `read_commands`, `read_errors`,
`nonfresh_reads`, `c2_marked_frames`, `reread_ranges`, `suspicious_ranges`,
`out_of_step_ranges` (suspicious audio that stayed out of step with the audio
before it, which the log reports as a timing problem) and `displaced_reads`;
ranges are source disc frames before sample correction. Each
`displaced_reads` entry holds a reread block's `source` range and
`displacements`, one signed frame distance per reread that returned audio from
another position. A pass has `skipped_turns` when at least three rereads of a
damaged stretch, a run of neighbouring reread blocks, were displaced by whole
turns of the disc: each entry holds the `source` range from the first to the
last block with such a read, the number of such `reads` and the distinct
signed `turns`. A pass whose commands were aligned, on a drive without accurate
stream, has `alignment` in its recovery record, null otherwise: `shifted_reads`
with `minimum_shift_frames` and `maximum_shift_frames`, `unmatched_reads`,
`incomplete_reads`, and `synchronisations`, each with the
`sector` a position was taken at, the `trial_offsets` in frames (null for a
trial that was not found), their mean `offset_frames`, and its `source`:
`trial_reads` made in this pass, `earlier_audio` when the audio an earlier pass
delivered up to that sector gave it without trials, or `earlier_position` when
the position an earlier pass took for the same sectors was used again, with
that pass's trial distances.
Repair
publication adds a separate `repair` document without rewriting the original
result. An initial manifest has `result: null`.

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

Verification uses the same CTDB/AccurateRip result structures as other reports.
The CTDB result records the validated repair reference and lookup hash. Its scalar
zero-offset CRC is omitted because repair validation need not measure that alignment;
the match records the validated CRC and offset. AccurateRip is `Not run` when it
was not rechecked. Omitted track verification arrays do not claim individual track checks. Fixed explanatory prose belongs in the human-readable log. `Prepared`
describes the recorded preparation event, not a new drive pass or completed
publication. Publication remains recorded by its journal.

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

Resolved metadata and output mapping are recorded once. Per-file input slices
reference the output filename instead of repeating the output record. Source
`name` is the CUE reference; `path` is the resolved file location. They can differ.
Filesystem inode/device identities remain private runtime state. Source PCM hashes,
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
inputs and processing when applied. `settings` contains codec and audio/tagging
choices; `encoder` identifies the executable actually used. Tags, artwork hashes,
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
and flags. Source identities protect editable projects against changed input.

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

The project path is already derived as `copy.oacdisc` next to the receipt. The
image path is retained because extraction naming and subdirectories can vary.
Both hashes and the bounds check on the relative image path remain necessary.
`read_problems` lists what was wrong with the source read: suspicious
positions, read errors, database mismatches, assumed gaps and approximate
indices. The copy window asks before writing an image that has any, again
after a restart. `warnings` are notices that need no decision, and
`metadata_summary` says which disc information was read.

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

`dropped_edge_frames` is written before the recorder is used: how many sample
frames the write correction pushed off each end of the disc and whether they
were digital silence. `recorder_diagnostics` holds what the recorder reported
during the burn, including refused commands with their sense data.
`result.notes` are remarks that are not warnings, and the verification result
counts the frames it could not compare at each end
(`uncompared_leading_frames`, `uncompared_trailing_frames`) because a read or
write correction puts them out of reach. Its `comparison` is the first read of
the disc; `reread_sectors` counts the sectors read again where it differed, and
`still_differing_frames` the frames that differed on every read (null when
nothing was read again). `write_speed` is the speed selected (0 for the
recorder's default) and the speed measured over the Writing stage, in kB/s;
it is absent when the write was too short to measure.

`copy_source` is present only when a CD copy is written, and is saved with the
first report before the recorder is used. Read-back compares the burn with the
copy image only, so it keeps the `read_problems` and `warnings` of the copy's
receipt. `read_problems_accepted` is true when the user chose **Write anyway**
for those problems; a copy with read problems is not written otherwise. It is
false when the read had none.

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
structures as writing. `recorder` identifies hardware; the common `writer` field
identifies the software. Null options/result mean the test disc has not been burnt.
The disc is EAC's offset test CD, made on demand; no audio file is kept.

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

Typed internal values continue to use one `RecordCodec` implementation:

```json
{"record": "qualified.ClassName", "fields": {}}
```

Its scalar wrappers are `{"enum":"qualified.Enum","value":"..."}`,
`{"path":"/..."}`, `{"bytes":"base64"}` and `{"asset":"sha256"}`.

Repair publication freezes one manifest containing its repair document, not two
copies of the repair. It derives both output documents from that snapshot:

```json
{"report":"...","manifest":"...","output_tasks":[],"template":{"repair":{}}}
```

The remaining small purpose-specific payloads retain their existing shapes:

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
conversion, drive findings and 2,049-bin stereo noise profile. These are complete sample documents, not the
abbreviated examples above. Durations are real measurements and can vary slightly.

| Sample | Before, bytes | After, bytes | Reduction |
| --- | ---: | ---: | ---: |
| Encoding | 2,159 | 1,507 | 30.2% |
| Prepared repair | 2,237 | 1,959 | 12.4% |
| Drive detection | 1,847 | 1,833 | 0.8% |
| Noise profile | 45,362 | 45,291 | 0.2% |

Detection mainly gains concrete field names; the readings are retained. Noise
spectra are payload and remain intact. Size reductions are not obtained by hiding
read results, declaring missing measurements successful or removing reference
hashes. Source reads, output validation and database matches remain distinct.
