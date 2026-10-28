# CTDB regression fixtures

`reference.json` contains fixed TOCID, CRC, syndrome and parity expectations for
synthetic stereo PCM. `helpers.py` generates that PCM and bounded XML responses
with fabricated entry IDs and confidence. These are not live database matches.

Programs contain 83, 80 and 41 sectors, with first-track pregaps of 0, 3 and 0
sectors. Each has two tracks, with the second starting 20 sectors after the first.
A xorshift32 sequence seeded with `0x31415926` supplies little-endian stereo frames.
Cases cover sample offsets -5879, -100, -1, 0, 1, 100 and 5879.

`with-metadata.xml` is synthetic data covering an empty metadata element in a
verification response. Tests exercise online/cache lookup and saved responses,
including entry-count limits.

Tests independently select PCM windows, calculate CRCs, check scalar signature
arithmetic and legacy parity conversion, and run full extraction with the fixed
expectations. No network or external application is required.
