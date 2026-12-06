# Read limits and drive cooling

`ExtractionSettings.policy` stores a typed `ReadPolicy` in the extraction plan.
The same plan is used for hardware and virtual drives, and its policy survives
saved-job serialization. The settings UI converts minutes to seconds and uses
`None` for a disabled duration limit.

`ReadingSchedule` owns elapsed reading time and scheduled rests. It does not
select audio or change the secure reader's vote. `AcquisitionSession` checks
the schedule before each device read, including secure rereads and edge reads.

## Stopping on errors or a time limit

With **Skip track extraction on read or sync errors** enabled, a failed read,
short audio transfer or read timeout stops that output batch. In secure mode a
block delivered with suspicious audio stops it as well.
The result records the pass as skipped and retains its read measurements. The
job continues with later independent batches. Invalid response structure,
oversized buffers, media changes and disconnected drives still fail the job.

A duration limit compares each pass's elapsed time with the selected source
duration multiplied by the configured value. Checks run between commands and
during cooperative waits. An in-flight native device command cannot be forcibly
interrupted by this policy and may return after the limit. Deliberate cooling
time is excluded. Test and Copy have separate limits.

An automatic stop prevents further passes of that batch. A shared image, range
or set of index files is not published partially. Already completed reads within
the batch retain their measured results, but the output remains skipped. Later
independent track files can still complete. No missing PCM is invented to fill
the skipped output.

## Cooling

The interval accumulates elapsed time in read passes across the job. Time spent
between passes, such as publishing or encoding files, does not advance it. At
the next acquisition boundary after the interval, the extraction worker waits
for the configured duration and reports that it is cooling the drive.
Cancellation and Skip Track remain responsive throughout the wait. Reading
resumes with a new cooling interval.

Cooling does not issue a spin-down command or change read speed. A drive may
spin down according to its own idle policy. Its next normal acquisition handles
the return to reading; speed control and initial spin-up retain their separate
settings and implementation.

## Reference and validation

The skip option, the duration limit as a multiple of real time and the rests
counted in minutes follow EAC's corresponding options, which apply in every read
mode. The native implementation uses monotonic timing with subsecond precision
and cancellable worker waits.

`tests/scheduling/` covers exact PCM after rests, local duration limits, media
change failures, cancellation, saved-plan round trips and skipped connected
outputs. The virtual-drive tests advance a simulated clock through its ordinary
read latency and wait interfaces. Native adapter tests cover short audio reads
and preserve fatal handling of oversized or malformed responses. Physical
temperature, spin-down timing and drive behavior after long rests still require
hardware testing.
