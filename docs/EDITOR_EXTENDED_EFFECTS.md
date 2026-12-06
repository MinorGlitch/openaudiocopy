# Smoothing, delay effects and waveform replacement

These effects operate on the editor's unchanged audio snapshot and return a
bounded stream for its normal preview/apply workflow. They do not write source
files. They use the existing NumPy dependency and the ordinary sample reader.

## Typed settings and entry points

Every setting is a frozen dataclass with a channel mask: 1 for left, 2 for right,
3 for both. Renderers accept `(source, region, effect, cancel, chunk_frames)` and
yield only the requested stereo frames, preserving unselected channels.

| Module | Settings and defaults | Limits |
| --- | --- | --- |
| `core/editor/smoothing.py` | `Smooth(channels=3)` | Any nonempty valid selection |
| `core/editor/delays.py` | `Echo(delay_frames=8820, gain_percent=70, channels=3)` | Delay 0 through 88,200 frames; volume 0 through 100 |
| `core/editor/delays.py` | `Phaser(delay_frames=441, gain_percent=70, channels=3)` | Delay 0 through 2,205 frames; volume 0 through 100 |
| `core/editor/delays.py` | `Flanger(delay_frames=4410, period_frames=441, gain_percent=70, channels=3)` | Delay 0 through 88,200 frames; period 1 through 88,200; volume 0 through 100 |
| `core/editor/delays.py` | `Reverb(delays_frames=(10,124,203,391,605,952), gains_percent=(60,70,78,65,43,27), channels=3)` | Exactly six integer delays 0 through 8,820 and six integer volumes 0 through 100 |
| `core/editor/waveform_replacement.py` | `ReplaceFrequencies(channels=3)` | At most 2,032 selected frames, with sufficient original audio on both sides |

The renderers are `render_smoothing`, `render_delay` and `render_replacement`.
Time parameters count stereo frames at 44,100 Hz. UI milliseconds are a display
conversion, not the stored unit. EAC's sliders move some values in ten-frame
steps; the portable models can represent every frame inside the same range.

## Smoothing

The kernel is `[1, 2, 4, 2, 1] / 10`, with signed division truncating toward
zero. OpenAudioCopy applies it to the original neighbors centered on each
selected frame; earlier output never feeds back into later frames. At a
document edge, the closest existing sample supplies missing neighbors. This
preserves constant audio without reading beyond the document.

The result is independent of read/output chunk sizes, and frames outside the
selection remain untouched.

## Delay equations

Let `Z(a/b)` mean signed division toward zero and `clip` mean signed 16-bit
saturation. `X(t)` is an original channel sample and `H(t-d)` its delayed original
sample, with silence before the document. `g` is the integer percentage.

| Effect | Output |
| --- | --- |
| Echo | `clip(Z((100*X(t) + g*H(t-d)) / (100+Z(5*g/10))))` |
| Phaser | `clip(Z((100*X(t) - g*H(t-d)) / (100+Z(5*g/10))))` |
| Reverb | `clip(Z((100*X(t) + sum(g_i*H(t-d_i))) / (100+Z(4*sum(g_i)/10))))` |
| Flanger | `clip(Z((100*X(t) - Z(g*H(t-d+z)/100)) / (100+Z(5*g/10))))` |

For flanging, `z = trunc(((sin(2*pi*n/period)+1)/2)*delay)`, with `n` counted
from the selection start. The same phase applies to both channels. Phase advances
once per stereo frame and does not restart at block boundaries. The flanger's
inner division by 100 is chosen to match EAC's flanger output, so its volume is
not interchangeable with the phaser's.

Delays read only original samples within valid document bounds, never audio
already edited by the same operation. Settings with period zero are rejected
when created. Python/NumPy sine is not claimed to match any other
implementation's last-bit rounding.

## Replace Frequencies

Despite its name, EAC's Replace Frequencies command is not an FFT filter. It
rebuilds the selected damage from matching waveforms found nearby, continued
from before and after the selection. OpenAudioCopy works the same way:

1. Choose `N`, the smallest power of two at least selection length plus 16,
   with a minimum of 256 and maximum of 2,048.
2. Read at most 32,768 original frames on each side. Each side needs at least
   `2*N` frames. No silence is invented when surrounding audio is unavailable.
3. For each selected channel, search backward over candidate windows. Score a
   candidate after fitting its DC difference and a gain trend from the two
   halves, using magnitude thresholds 100, 10, 1 and 0. A stable fit needs five
   usable ratios in each half. Constant windows use a DC-only fit.
4. Retain the closest candidate on equal scores. Apply its fitted DC and gain
   trend to the continuation. Gain must stay between 0.25 and 4 throughout the
   reference and predicted continuation; otherwise reject that candidate.
5. Blend the left and right predictions with a half-cosine crossfade and replace
   only selected samples. Final values truncate toward zero and saturate to
   signed 16-bit PCM.

Each channel's fit uses only that channel's samples, and each threshold pass
counts its samples once. The gain used to rank a candidate is also applied to
its continuation, and fits are bounded. Only the user's selection changes; the
surrounding windows used as context are left as they were. The prediction still
needs listening and review; it does not establish what an unrecoverable
original sample contained.

The 2,032-frame limit follows from the largest window: 2,048 frames less the
16-frame margin. Candidate scoring uses batches of at most 64 windows. It does
not allocate a matrix covering the entire document or every candidate
simultaneously. Cancellation is checked between candidate batches and before
publishing every output chunk.

## Validation

Independent scalar tests cover each delay equation, including signed division,
saturation, zero volume, leading document padding and the flanger's inner
division. Cross-channel and cross-chunk checks cover flanger phase continuity.
Smoothing tests use independently computed fixed-kernel expectations and check
document edges, selection boundaries and immutable input.

Waveform fixtures rebuild authored periodic passages exactly, test DC and gain
continuations, preserve the other channel, and reject unstable fits or missing
context. Cancellation and short-read tests exercise every renderer. These are
portable algorithm tests, not claims of bit-identical output with EAC.
