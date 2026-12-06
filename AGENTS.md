# Python readability

- Write functions in logical paragraphs. Separate validation, preparation,
  state changes, side effects, and results with a blank line when the task changes.
- Keep statements that perform one step together. Do not add a blank line after
  every statement or between a condition and its body. Keep a value's preparation
  beside its immediate use; control-flow keywords alone do not need blank lines.
- In Qt constructors, separate widget setup, layout assembly, signal connections,
  and initial state. Group each widget's related configuration together.
- Use one statement per line. Prefer explicit branches over dense conditional
  expressions when the decision takes effort to read.
- Expand calls and collections when their arguments represent distinct concepts.
  Use trailing commas to preserve that layout through Ruff. Keep simple calls short.
- Name arguments when positional values hide their meaning, especially when
  constructing domain records with several fields.
- Split long routines at meaningful operation boundaries. A helper should explain
  a step, not merely move an arbitrary number of lines out of its caller.
- Add comments for non-obvious intent or constraints, not to narrate each statement.
- Ruff handles mechanical formatting, but does not choose logical paragraphs.
  Use its 88-column target. Add logical spacing while writing or reviewing code,
  then run Ruff and inspect the result.
- Keep formatting-only changes free of behavior changes and unrelated refactors.

# Naming

- Name the actual data or operation: read statistics, verification ranges,
  calibration results, source locations, PCM files and adapter interfaces.
- Give different concepts different names. A checksum match, a fresh drive read
  and a successfully written file are separate results.
- Use established audio terms where they add precision. Explain internal details
  in comments and developer documentation; write UI text around the user's task.
- Update callers, tests, saved-field readers/writers and documentation together
  when renaming a concept. Do not add aliases for unreleased internal names.

# Extraction logs

- Use EAC's section order, field names and result conventions for human-readable
  extraction logs. Consult docs/extraction/EXTRACTION_LOGS.md when the format is unclear.
- Identify OpenAudioCopy in the log header by default. The opt-in EAC log
  compatibility setting may substitute EAC's header; always retain OpenAudioCopy's
  actual writer identity and version in the manifest. Report only measured facts
  and keep detailed native diagnostics in the machine-readable manifest.
- Preserve original Test/Copy results when adding a repair outcome; repaired
  output must not be presented as a new successful drive read.

# Virtual-disc support

- Every implemented audio, metadata, verification, output and drive-configuration
  feature must be usable in the virtual workspace without a physical drive or
  internet connection. Add an appropriate scenario and integration coverage when
  adding a feature; document any genuinely hardware-only limitation explicitly.
- Keep simulation in `demo/` behind the ordinary device and service interfaces.
  Do not add fake success results or alternate processing algorithms to the UI.
- Synthetic disc requests must stay in the closed demo transport. Keep virtual
  library, cache and drive settings separate from the user's real-drive data.
- Keep the realistic full album and short test albums. Generate PCM on demand,
  not by allocating a whole disc. Freeze expected service responses separately
  from device faults; never calculate expected verification values from damaged
  reads at runtime. Demo records test integration, not algorithm conformance.
