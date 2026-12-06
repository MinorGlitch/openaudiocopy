# Audio-file comparison

**Tools → Compare WAVs** accepts WAV, FLAC, MP3, ALAC and Opus files of CD
audio (stereo 44.1 kHz, 16-bit). Select the first file, then the second, and
the comparison starts immediately. It needs no CD or network access and never
modifies the input files. Valid empty WAVs, including fully trimmed index
outputs, can be compared. The tool rejects a FLAC without a declared sample
count, because a zero in STREAMINFO can mean an unknown length as well as empty
audio.

The result reports whole-file PCM equality and matching overlap at an offset as
separate outcomes. Tags, artwork and container bytes do not affect PCM
equality. A file with extra leading or trailing audio never counts as identical
to its shorter counterpart. Different stereo samples and unmatched edges have
separate rows. Coordinates are sample frames, and each frame holds a left and a
right 16-bit value. End positions are exclusive.

Offset means **second-file position minus first-file position**. A 47-sample
prefix in the second file produces +47. Reversing the files produces -47. The
default search is ±2,351 samples, and the dialog allows up to ±44,100. Repeated
or silent audio, conflicting matches and too few matching audio sections leave
the offset undetermined. The dialog then reports **Offset not determined** and
says whether several alignments remain plausible or the files have too little
distinctive audio. Short files and conflicting offsets have their own
explanations. Two identical silent files can still have identical PCM. The
exact comparison runs whether or not offset detection succeeds.

Select a region and use **Listen to first** or **Listen to second**. Paired
regions play the corresponding audio with up to two seconds of surrounding
context. An audition plays at most ten seconds from the start of that context.
A one-sided unmatched edge enables only its own file. Stop and closing the
dialog release playback. Comparison and audition use the app's existing output
selection and volume.

## Responsibilities

- `core/comparison/model.py` defines options, compared ranges and results in
  sample units.
- `core/comparison/offsets.py` samples bounded 294-frame anchors in the region
  where the two files may overlap. `anchor_scores.py` counts equal stereo frames
  at **every complete placement** in each search window. It keeps alternatives
  with at least 50% agreement, including damaged anchors with no exact match.
  Bitsets calculate those counts, so there is no quadratic Python
  sample/offset loop.
- `core/comparison/offset_matches.py` confirms a candidate only when at least
  two nonoverlapping observations show 90% or greater agreement. For every
  competing candidate, two such observations must also show less than 50%
  agreement at the rival placement. Both placements must be fully observable,
  because an unavailable edge cannot rule out another offset. Observing the same
  anchor again from the other file does not count twice. Distinct audio
  elsewhere can therefore resolve a repeated intro, while damaged repetition
  stays inconclusive.
- `core/comparison/scan.py` compares the full streams at their original
  positions and, when one is established, at the global offset. It counts every
  mismatch and unmatched frame, checks declared lengths, and merges regions
  across read-buffer boundaries. By default it keeps at most 1,000 regions and
  still counts all of them. The UI states when it lists only the first regions.
- `audiofiles/blocks.py` adapts the shared callback reader to a bounded
  iterator. Each decoder has a four-block queue, with blocks limited to 64 KiB.
  Early exit, an error or parent cancellation stops and joins the producer. Full
  FLAC scans run the pinned decoder through EOF, including its whole-stream MD5
  check.
- `application/comparison.py` inspects file identities, runs the probes and
  scans, reports progress and maps audition ranges. It owns no Qt objects and
  creates no temporary audio copies. Identity checks run before and after
  reading and audition.
- `ui/workflows/compare_audio.py` owns presentation and the cancellable task.
  The ordinary playback service owns audition. Cancellation does not publish a
  completed comparison, and shutdown waits for worker and playback cleanup.

Probe windows, candidate offsets, reader queues and retained regions have
explicit limits that do not depend on input duration. Comparison scans all
source frames, including unmatched tails. A shifted comparison needs a second
full scan, and FLAC probes use bounded decoded windows. Cancellation checks run
between bounded operations.

The 90% support and 50% alternative thresholds are conservative comparison
rules. They are not probabilities and do not guarantee a corruption tolerance.
The detector samples bounded regions. It cannot recover arbitrary edit history
or guarantee an offset when the distinguishing material is unsampled or
heavily damaged. Conflicting supported offsets remain inconclusive. The
separate full PCM scans always report actual differences and uncovered edges,
whatever the offset result.

## Offline exercise and validation

Open **Help → Virtual CD drive… → Create audio comparison examples…** and
choose a folder. The generator writes a new subfolder with eight-second
virtual-album clips and a README that lists the expected comparisons. It
includes WAV/FLAC equality, a +47-sample shift, ten damaged frames, a shortened
tail and ambiguous silence. The expected results come from the changes the
generator authored, and the comparison algorithm plays no part in them. The
same menu also works on ordinary saved virtual-disc extractions and split
outputs.

`tests/comparison/` checks independent PCM fixtures, byte-fragment/chunk
boundaries, positive/negative shifts, unequal lengths, reversed file order,
periodic audio, region caps, malformed WAVs, corrupt FLAC MD5, source changes,
cancellation, UI selection and corresponding audition, and the offline
examples. Playback tests use a deterministic output adapter, so they do not
establish audible quality on every operating system.

Separate core and integration verifiers reviewed this workflow. Follow-up cases
found two faults. Discovery by exact matches alone could hide damaged
alternatives. Treating every local match as a permanent veto rejected a
repeated intro followed by unique audio. Agreement scoring and independent,
comparable observations fix both cases. Scalar score checks, WAV/FLAC
reproductions in both orders, and unavailable-edge ambiguity cases cover the
revised policy. The comparison and playback suites pass on macOS and in the
Linux container, including the virtual-range extraction comparison. Ruff and
Pyrefly pass. Windows execution and audible hardware-output validation remain
untested for this workflow.

Very repetitive noisy audio can slow the largest search. With the default
294-frame anchors at the UI's maximum ±44,100 search, an independent
sparse-noise probe took about four seconds. The maximum internal anchor/probe
settings take longer. These cases stay cancellable during scoring. The default
settings and the maximum options have explicit window and memory bounds.
