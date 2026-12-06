# Clipboard mixing, template replacement and peak ranges

These operations use immutable `AudioSamples` inputs and return analysis results
or bounded PCM chunks. They do not publish files, change the document, manage
undo, or apply metadata. The editor prepares a preview from the current snapshot
and commits it through the existing document history.

## Paste Mix

`core/editor/mixing.py` provides `Mix` and `render_mix`. The four levels describe
the original and clipboard contributions at the beginning and end. An omitted
ending level keeps that contribution constant. Defaults are 0.5 and 0.5.
Channels use the existing left/right/both mask. The clipboard starts at frame
zero and must cover the complete selected interval. Extra clipboard audio is
not used. The rendered interval has exactly the selection's length.

EAC's “Mix Properties” dialog has original and clipboard labels and start/end
controls.

OAC computes 15-bit integer weights from the original/clipboard balance,
interpolates those weights and truncates the mixed signed sample toward zero
before signed-16-bit saturation; this arithmetic is chosen to match EAC's mixed
output. OAC also allows independently specified contribution levels. Ramps
reach the requested end level at the selection's final frame, as the existing
Fade operation does; one frame uses the start levels. Reads stay within the
chosen source intervals.

## Find & Replace

`core/editor/templates.py` provides:

- `search_template(source, template, selection, cancel, ...)`, which returns a
  `TemplateMatch` or `None` when there is no complete valid placement.
- `render_replacement(source, region, replacement, cancel, ...)`, which overwrites
  the chosen channels without inserting or deleting frames. `source_start`
  selects the incoming interval, allowing aligned Replace From File operations
  to share the same renderer.

Like EAC's, OAC's Find & Replace uses the **same clipboard audio for matching
and replacement**. It is not a search clip plus a second replacement clip. The
search finds a frame position; the replacement then overwrites the clipboard's
length from there.

The score is the sum of squared signed-sample differences, using the first
`min(clipboard frames, 4096)` frames and the selected channels. Search extends
1,024 frames around the selected candidate interval. With only a cursor, the
search selection is a clipboard-length interval at that position. This scoring
and margin are chosen to match EAC's results. The earliest minimum wins, and
the result also reports the number of equally good positions. A zero score
describes only the compared prefix when the clipboard exceeds 4,096 frames. It
is not a claim that the entire clip matches.

OAC examines every complete placement in the bounded interval, including its
last position. It rejects placements extending past EOF. An empty search does
not return a guessed frame zero. Searching never applies the replacement;
position, approximate error and ties remain available for preview. Replacing
copies exactly the clipboard length and respects channel selection.

The search reads at most 4,096 reference frames. Candidate batches default to
1,024 positions and all reads stay within 65,536 frames. NumPy correlation and
rolling energies produce the integer squared-error score without a Python loop
over every candidate sample. Each float64 correlation product and partial sum
is an exactly representable integer below `2**53`; accumulation and final scores
use int64. Cancellation is checked between channels and batches. Memory use does
not grow with the search interval or total document length.

## Peak actions

`core/editor/peaks.py` provides `scan_peak`. Its `PeakResult` identifies the first
largest absolute sample, its channel, a `selection_range`, and an `audition_range`.
Optional region/channel arguments restrict analysis. Empty audio or silence
returns no peak. Results are measured directly from complete stereo frames,
including right-channel tails and the magnitude 32,768 of sample −32,768.

EAC's editor menu has Select Peak Range and Play Peak Range. It does not supply
a Next Peak command. Select Peak Range refreshes the global peak when necessary
and selects `peak - 3` to `peak + 5`. This is a small eight-frame edit
selection, not the audition interval.

Play Peak Range uses `peak - 44100` to `peak + 44100`, plays both channels and
loops until stopped. OAC uses the normal transport and stops after that interval
instead of looping as EAC does; playback can be started again with the
same command. Both OAC ranges clip to `[0, document frames)`, preserving the
final frame, and the peak scan covers every sample, as described above.

## Validation

`tests/editor/test_mixing.py`, `test_templates.py` and `test_peaks.py` use direct
scalar expectations and authored PCM. They cover channel isolation, endpoint
levels, saturation, truncation, selected bounds, exact output lengths, earliest
ties, ambiguity, whole-template overwrite with prefix-only scoring, minimum
signed samples, file tails, cancellation, short reads and different chunk sizes.
These are native algorithm checks. They do not claim bit-identical output with
EAC or real-device playback validation.
