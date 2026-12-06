# Audio-file comparison

**Tools → Compare WAVs** accepts WAV, FLAC, MP3, ALAC and Opus files of CD audio
(stereo 44.1 kHz, 16-bit). Select the first file, then the second; comparison starts immediately.
No CD or network access is required. Input files are never modified.
Valid empty WAVs, including fully trimmed index outputs, can be compared. A FLAC
without a declared sample count is rejected because zero in STREAMINFO can mean
unknown length rather than empty audio.

The result distinguishes whole-file PCM equality from matching overlap at an
offset. Tags, artwork and container bytes do not affect PCM equality. A file with
extra leading or trailing audio is never described as identical to its shorter
counterpart. Different stereo samples and unmatched edges have separate rows.
Coordinates are sample frames, each containing a left and right 16-bit value;
end positions are exclusive.

Offset means **second-file position minus first-file position**. A 47-sample
prefix in the second file produces +47. Reversing the files produces -47. The
default search is ±2,351 samples; the dialog allows up to ±44,100. Repeated or
silent audio, conflicting matches and too few matching audio sections leave
the offset undetermined. The dialog reports **Offset not determined**, explaining
whether several alignments remain plausible or there is insufficient distinctive
audio. Short files and conflicting offsets have their own explanations.
Two identical silent files can still have identical PCM.
The exact comparison runs regardless of offset-detection success.

Select a region and use **Listen to first** or **Listen to second**. Paired regions
use corresponding audio with up to two seconds of surrounding context. An
audition plays at most ten seconds from the start of that context. A one-sided
unmatched edge only enables its own file. Stop and dialog close release playback.
Comparison and audition use the app's existing output selection and volume.

## Responsibilities

- `core/comparison/model.py` defines options, compared ranges and results in sample units.
- `core/comparison/offsets.py` samples bounded 294-frame anchors in the potentially
  overlapping domain of both files. `anchor_scores.py` counts equal stereo frames
  at **every complete placement** in each search window. It retains alternatives
  with at least 50% agreement, including damaged anchors with no exact match.
  Bitsets calculate those counts without a quadratic Python sample/offset loop.
- `core/comparison/offset_matches.py` confirms a candidate only with at least two
  nonoverlapping observations having 90% or greater agreement. For every competing
  candidate, two such observations must also show less than 50% agreement at the
  rival placement. Both placements must be fully observable; unavailable edges
  cannot rule out another offset. Reobserving the same anchor from the
  other file does not count twice. A repeated intro can therefore be resolved by
  distinguishing audio elsewhere, while damaged repetition stays inconclusive.
- `core/comparison/scan.py` compares full streams at original positions and, when
  established, at the global offset. It counts every mismatch and unmatched frame,
  checks declared lengths, and coalesces regions across read-buffer boundaries.
  It retains at most 1,000 regions by default while counting all regions; the UI
  explicitly reports when only the first regions are listed.
- `audiofiles/blocks.py` adapts the shared callback reader to a bounded iterator.
  Each decoder has a four-block queue, with blocks limited to 64 KiB. Early exit,
  error or parent cancellation stops and joins the producer. Full FLAC scans run
  the pinned decoder through EOF, including its whole-stream MD5 check.
- `application/comparison.py` inspects file identities, performs the probes and
  scans, reports progress and maps audition ranges. It owns no Qt objects and
  creates no temporary audio copies. Identity checks bracket reading and audition.
- `ui/workflows/compare_audio.py` owns presentation and the cancellable task. The
  ordinary playback service owns audition. Cancellation does not publish a
  completed comparison, and shutdown waits for worker and playback cleanup.

Probe windows, candidate offsets, reader queues and retained regions have explicit
limits independent of input duration. Comparison scans all source frames,
including unmatched tails. A shifted comparison needs a second full scan, and
FLAC probes use bounded decoded windows. Cancellation checks run between bounded
operations.

The 90% support and 50% alternative thresholds are conservative comparison
rules, not probabilities or a guaranteed corruption tolerance. The detector samples
bounded regions; it cannot recover arbitrary edit history or guarantee an offset
when the distinguishing material is unsampled or heavily damaged. Conflicting
supported offsets remain inconclusive. The separate full PCM scans always report
actual differences and uncovered edges, regardless of the offset result.

## Offline exercise and validation

Open **Help → Virtual CD drive… → Create audio comparison examples…** and choose
a folder. The generator writes a new subfolder with eight-second virtual-album
clips and a README listing expected comparisons. It includes WAV/FLAC equality,
+47-sample shift, ten damaged frames, a shortened tail and ambiguous silence.
Expectations come from authored changes, not the comparison algorithm. The same
menu also works on ordinary saved virtual-disc extractions and split outputs.

`tests/comparison/` checks independent PCM fixtures, byte-fragment/chunk boundaries,
positive/negative shifts, unequal lengths, reversed file order, periodic audio,
region caps, malformed WAVs, corrupt FLAC MD5, source changes, cancellation, UI
selection and corresponding audition, and the offline examples. Playback tests
use a deterministic output adapter; these do not establish audible quality on
every operating system.

Review used separate core and integration verifiers. Follow-up cases showed that
exact-match-only discovery could hide damaged alternatives, while treating every
local match as a permanent veto rejected a repeated intro followed by unique audio.
Agreement scoring and independent, comparable observations address both cases.
Scalar score checks, WAV/FLAC reproductions in both orders, and unavailable-edge
ambiguity cases cover the revised policy. The comparison and playback suites pass
on macOS and in the Linux container, including the virtual-range extraction
comparison. Ruff and Pyrefly pass. Windows execution and audible hardware-output
validation remain untested for this workflow.

Very repetitive noisy audio can make the largest search slower. The default
294-frame anchors at the UI's maximum ±44,100 search took about four seconds in
an independent sparse-noise probe; the maximum internal anchor/probe settings
take longer. These cases remain cancellable during scoring. Default settings and
the maximum options have explicit window and memory bounds.
