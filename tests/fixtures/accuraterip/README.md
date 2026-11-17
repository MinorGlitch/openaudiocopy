# AccurateRip regression fixtures

These fixtures contain generated PCM recipes, fixed checksum expectations and
synthetic database responses. They contain no user audio or live lookup records.

- `reference.json` covers checksum boundaries, carry behavior and disc identifiers.
- `extraction.json` describes three-track discs, their PCM recipes and SHA-256
  digests, per-track v1/v2 checksums and disc identifiers.
- `virtual-disc.bin` is a synthetic response with fabricated confidence values
  of 5 for v1 and 7 for v2. It exercises offline verification with zero sample
  correction and does not represent a public database submission.

Expected values are fixed separately from fault injection. Tests must not replace
them with values computed from damaged reads or the implementation under test.
