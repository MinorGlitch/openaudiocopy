# Read limits and drive cooling

`ExtractionSettings.policy` stores a typed `ReadPolicy` in the extraction plan.
The same plan is used for hardware and virtual drives, and its policy survives
saved-job serialization. The settings UI converts minutes to seconds and uses
`None` for a disabled duration limit.

`ReadingSchedule` tracks elapsed reading time and scheduled rests. It does not
select audio or change the secure reader's vote. `AcquisitionSession` checks
the schedule before each device read, including secure rereads and edge reads.

## Stopping on errors or a time limit

With **Skip track extraction on read or sync errors** enabled, a failed read,
short audio transfer or read timeout stops that output batch. In secure mode a
block delivered with suspicious audio stops it as well.
The result records the pass as skipped and keeps its read measurements. The
job continues with later independent batches. Invalid response structure,
oversized buffers, media changes and disconnected drives still fail the job.

A duration limit compares each pass's elapsed time with the selected source
duration multiplied by the configured value. Checks run between commands and
during cooperative waits. The limit cannot interrupt a native device command
already in progress, so that command may return after the limit. Elapsed time
excludes cooling rests. Test and Copy have separate limits.

After an automatic stop, OAC runs no further passes of that batch. It publishes
no part of a shared image, range or set of index files. Reads already completed
in the batch keep their measured results, and the output stays skipped. Later
independent track files can still complete. OAC invents no PCM to fill the
skipped output.

## Cooling

The interval accumulates elapsed time in read passes across the job. Time spent
between passes, such as publishing or encoding files, does not advance it. At
the next acquisition boundary after the interval, the extraction worker waits
for the configured duration and reports that it is cooling the drive.
Cancellation and Skip Track respond during the wait. Reading resumes with a new
cooling interval.

Cooling sends no spin-down command and leaves the read speed unchanged. A drive
may spin down by its own idle policy. Its next normal acquisition then reads from
it as usual. Speed control and initial spin-up keep their own settings and code.

## Reference and validation

The skip option, the duration limit as a multiple of real time and the rests
counted in minutes follow EAC's corresponding options, which apply in every read
mode. The native implementation uses monotonic timing with subsecond precision
and cancellable worker waits.

`tests/scheduling/` covers exact PCM after rests, local duration limits, media
change failures, cancellation, saved-plan round trips and skipped connected
outputs. The virtual-drive tests advance a simulated clock through its ordinary
read latency and wait interfaces. Native adapter tests cover short audio reads
and check that oversized or malformed responses stay fatal. Physical
temperature, spin-down timing and drive behavior after long rests still require
hardware testing.
