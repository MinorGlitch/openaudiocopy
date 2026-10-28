# CTDB repair regression fixtures

`reference.json` and `recovery.bin` contain fixed expected checksums and recovery
data for generated audio. PCM uses xorshift32 with seed `0x31415926`, 133 sectors,
two tracks at sectors 0 and 20, and no initial pregap. No user audio is included.

JSON records CRCs, lookup syndromes and recovery-matrix hashes at sample offsets
-5879, -17, -1, 0, 1, 17 and 5879. The binary contains the zero-offset matrix:
16 planes of 11,760 little-endian unsigned 16-bit values, coefficient-major.
Its SHA-256 is `0e3652df95d1f80235d44e0b5ce5749c9bccee21df20b9ad777665daa47cd4af`.

Tests compare the recovery data with these fixed expectations, inject known
changes into generated audio, and require exact restoration. CRC deltas and
finite-field error polynomials also have independent expectations. Tests require
neither .NET nor network access.
