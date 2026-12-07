# EAC-format reference logs of virtual-disc rips

Each pair of logs is one rip of the short test disc in the virtual workspace,
run through the application's task catalog, rendered as a normal log and in
EAC log compatibility mode (`-eac`). The rips are defined in
`tests/support/virtual_rips.py`:

| Log | Arm | Rip |
| --- | --- | --- |
| `tracks-timing-problem` | ordinary tracks | Secure Test & Copy; the drive loses its position in one block, so track 1 has a timing problem and an AccurateRip mismatch |
| `tracks-burst-test` | ordinary tracks | Burst read mode, test extraction only |
| `range-copy` | range | Secure Copy of sectors 1500-3749 |
| `image-accuraterip-mismatch` | range (image) | Secure Test & Copy of the image; every AccurateRip record holds other checksums |
| `index-unconfirmed` | index | Secure Copy of index files; the third track's AccurateRip records have no confirmations |

Before rendering, the run's start and completion times are set to
`2026-12-01T09:05:00+00:00`, each file's read time to 2 seconds, in UTC, and the
program version to `0.1.0`, so a new release leaves the logs unchanged.
Every other line is the rip's own result. The logs are frozen: a change to them
is a change to the log format or to the virtual disc, and must be reviewed as
such. They are not captured EAC logs.
