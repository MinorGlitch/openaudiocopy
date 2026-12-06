# TAO image gap removal

Tools → Remove Gaps from TAO Images reads a CUE sheet referencing one 44.1 kHz,
16-bit stereo WAV image. It finds digital silence near later track starts and
shows each candidate before writing anything. It selects nothing automatically.
The user
chooses which gaps belong to the recording process and saves a corrected image
in a chosen folder. The original WAV and CUE remain unchanged.

A silent interval cannot establish that a recorder inserted it. Intentional
pauses can look identical. The review therefore shows the source image, track
boundary, measured silent interval, removable sector count and total sample
counts before and after the selected removals.

The tool removes only complete silent sectors. Both samples of every discarded
stereo frame must be exactly zero. The tool rounds runs inward to sector
boundaries; nonzero samples and any partial-sector silence remain untouched. It
shifts CUE positions by the exact number of removed sectors. A selected track
start inside its removed silence moves to the beginning of that cut. Another
index inside the cut blocks the candidate. The tool rejects selections that
would erase a track. Declared `PREGAP` and `POSTGAP` silence is not part of the
WAV and stays unchanged.

The result is `<cue stem>_corrected.wav` and `<cue stem>_corrected.cue`.
The tool never overwrites existing files. CUE metadata, repeated REM values,
flags, ISRCs and all other accepted declarations survive; only FILE, CDTEXTFILE
and INDEX references change. CUE output is UTF-8 with a BOM. The tool validates
a CDTEXTFILE sidecar and copies it byte for byte, with every language block. It
reports extra WAV container metadata as omitted, because the new file contains
PCM. This utility accepts only WAV images, as EAC does, so it never decodes a
lossless compressed image and strips its metadata.

## Implementation

- `core/cue/tao.py` owns the bounded zero-run scanner, cut validation and exact
  CUE address changes. It has no filesystem or Qt dependencies.
- `application/tao_images.py` uses `FileSource` for the complete input stream and
  the shared WAV writer, independent output reread and no-overwrite publisher.
  The scan records the source PCM checksum. Saving rereads the complete source,
  rechecks every discarded byte, and compares the source checksum with the review.
  CUE and sidecar changes also invalidate the review.
- `ui/workflows/tao_images.py` owns selection and presentation. Scanning, writing,
  rereading and example generation run through `TaskRunner`. Closing cancels and
  waits for the worker before deleting the window. The document window does not
  block the main application or depend on the inserted disc.

The tool processes audio in bounded blocks and never allocates PCM for the
whole image. It stages the corrected PCM and files beside the destination, and
publication rolls back its own links on failure or cancellation.
Cleanup failures are reported separately after a successful save.

## EAC behaviour

EAC 1.8 removes TAO gaps without a review, behind a progress window. Its
messages restrict it to a single image of uncompressed CD PCM.

EAC searches up to 750 sectors before and 300 sectors after each later
INDEX 01, clipped to the file and the previous search window, and removes the
first longest run of exactly zero stereo frames. OpenAudioCopy searches the
same window and offers that run as a candidate.

EAC also removes arbitrary sample counts, truncates the corresponding CUE
shifts to sectors, drops indices that fall out of order, and pads the final
audio to a sector. OpenAudioCopy deliberately leaves those behaviors out. Its
reviewed sector cuts keep exact CUE addresses and all nonzero audio, add no
tail samples and drop no indices.

This description has not been rechecked against a fresh EAC run.

## Virtual workspace and validation

In the virtual workspace the same window offers **Open example**. It generates
an ordinary 40-second, three-track WAV/CUE with authored two-second silent gaps
before tracks 2 and 3. Selecting both produces 36 seconds; the track starts move
from 0/12/28 seconds to 0/10/24 seconds. The production scanner and writer process
these files without simulated success paths.

The example can also be generated through
`demo.tao_images.write_tao_example(directory, CancellationToken())`.
`tests/tao_images` checks exact retained PCM, unchanged inputs, CUE positions,
block boundaries, first-longest tie handling, nonzero preservation, protected
indices, cancellation, changed inputs, publication conflicts, legacy CUE text,
CD-Text sidecars and asynchronous UI selection.
