# File-tool UI baseline

This pass compares the production Qt workflows with EAC 1.8's dialogs and the
work each one starts. It does not claim a fresh Windows runtime comparison. The
engine, file validation, publication and playback services remain shared.

| Screen | Original baseline | Restored behavior | Deliberate additions |
| --- | --- | --- | --- |
| Compare audio | EAC's comparison window has two filenames above paired Error type / Position columns, then OK. A separate compact progress form (Progress, bar, Cancel) runs the comparison. | Automatic comparison shows progress and Cancel; completion shows both files' difference positions and OK. Search options are behind Options. Times are readable; exact sample ranges remain in row tooltips. | FLAC and other supported file readers, bounded offset detection, aligned-versus-whole-file distinctions, corresponding audition and editor inspection. |
| Compression / decompression | File selection and codec conversion use the shared output path. Work/progress is separate from configuration. | Selection/preparation, editable output review, compact cancellable work, then an output-result list. Preset and destination controls do not remain on the running or completed screen. | Several output presets, metadata-loss review, native naming, retained queue tasks and restart recovery. |
| CUE splitting | Four commands select the four gap/index modes; copying uses the compact progress form. | CUE/options review remains editable until Start. Working view contains source/stage/progress and cancellation. Completion returns the file list, without stale editable settings or a second Start button. | CUE-first resolution of multiple input files, preset output, CD-Text language selection and explicit metadata-loss review. EAC selected one WAV before the CUE. |
| TAO gap removal | TAO gap removal runs behind the compact progress form. | Scanning and saving hide the candidate-selection form and show compact progress. Candidate review returns after work. The source label shows the filename, with the complete path in its tooltip. | Unchecked reviewed removals and exact-sector restrictions prevent EAC's silent automatic sample cuts and rounded CUE shifts. Originals remain intact. |
| Compression queue | EAC's queue window starts with Filename/Path list, followed by the sleep checkbox and Delete/OK. | List starts at the top; Filename and Path are the leading columns; pause and task actions stay below. No always-visible implementation explanation occupies list space. | State/progress columns, Resume, cancellation, repair/album cleanup and safe-discard confirmation remain connected to the real queue. |

The conversion and splitting review is intentional. Output naming, multiple codecs
and metadata-loss choices now need a decision before publication. These controls
belong in that review, not in the progress or results view. Task cancellation and
window shutdown continue to wait for the existing worker. Queued initial callbacks
are bound to their owning dialog so closing it cannot start later work.

Conversion, splitting and TAO review open as independent windows. Their files and
plans are separate from the inserted disc, and queue cancellation is scoped to the
job's tasks. Closing the application waits for those jobs to stop before closing
the queue. Comparison retains the modal baseline: its audition uses the shared
playback service, whose close path currently requires exclusive control. Making
comparison independent requires playback ownership first.

## Reference

The reference is EAC 1.8.

- Comparison follows EAC's difference coordinates and its imperfect alignment
  behavior. Native correctness checks are retained.
- In EAC, conversion uses the compression options set for extraction.
- [TAO behavior and deliberate corrections](TAO_IMAGES.md).

EAC's dialogs establish the layout; the work each command starts establishes
which form it uses.

## Validation

Tests exercise real menu workflows and real small file operations, cancellation,
comparison audition, CUE language selection and queue restart. Additional tests
hold workers while checking that settings and result actions are absent from the
working screen, then release them and check normal completion and result controls.
Offscreen screenshots were inspected at default and minimum sizes with light and
dark palettes for comparison, conversion, splitting, TAO and queue layout. Native
platform fonts and window decorations remain OS-dependent.
