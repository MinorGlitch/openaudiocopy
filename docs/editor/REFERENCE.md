# Audio editor algorithm reference

This is the implementation reference for the portable editor. Its operations
correspond to the processing commands of EAC 1.8's WAV editor. Where EAC's
results differ from a sound definition, OpenAudioCopy uses the sound definition
and says so here.

## Shared rules

- Positions count stereo frames. A selection is `[start, end)`. Left and right
  have independent effect masks, and edits never separate the channels in
  time.
- `trunc(a/b)` means division toward zero, including for negative samples.
  `clip16(x)` clamps to `[-32768, 32767]`.
- Preserve the exact length, unselected channels and every sample outside a
  selection. Read surrounding context from the unchanged operation input.
- Reject invalid parameters before processing. Cancellation or a short read
  must not publish a partial edit. Undo belongs to the document operation.
- Process floating-point filters without intermediate PCM clipping. Convert
  once on output with explicit rounding and saturation. The integer operations
  below keep their specified truncation. Do not depend on the host rounding
  mode.

## Gain, fades and normalization

Gain controls use true unity. A fade reaches its requested starting and ending
gains at the first and final selected frames. A one-frame fade uses the
starting gain. Logarithmic interiors use a −96 dB floor for a zero endpoint,
while the endpoint itself is exactly silent, so a fade to zero ends in silence.
Two zero endpoints produce silence. Gain, fade and normalization use symmetric
nearest-integer PCM rounding. Existing extraction fades keep their documented
processing definition, and an editor edit does not change extraction settings.

Normalization accepts a target in dBFS and uses
`32767*10**(target_dbfs/20)/peak` as its shared gain for both channels. This
avoids positive clipping at a 0 dBFS target and keeps the channels' relative
levels. Silence is a no-op. The peak measurement includes every selected
sample, including the final right sample, and treats sample −32768 as
magnitude 32768.

## DC correction

Manual correction adds each channel's signed offset, then clips. The UI
accepts separate left/right corrections in sample units.

Automatic correction uses the selected channel's complete streaming mean,
rounded symmetrically. It works on short selections and removes a constant
offset exactly, without the bias of a windowed estimate.

## Shared EQ and noise processing

Both effects process each channel independently with 4096-frame windows and a
2048-frame hop. The symmetric Hann window is `h[n]=0.5-0.5*cos(2*pi*n/4095)`.
Forward values represent the unscaled DFT of `x[n]*h[n]/32768`. Inverse values
are divided by 4096 and multiplied by 32768.

For selection start S, the first context window starts at S−2048. Subsequent
windows start at S, S+2048, and so on. The output at `S+j*2048+n` is the second
half of the preceding inverse window plus the first half of the current one.
Only selected output frames are replaced.

Context outside the selection is real audio from the document, and beyond the
file it is zero. The processor divides the accumulated output by the
accumulated Hann weights before PCM conversion. The symmetric Hann sum is
slightly below one at a 50% overlap, and this normalization makes flat EQ and
zero reduction transparent. Only the combined result is clipped, so a boosted
component keeps its full value until its overlap has been combined. Both
effects use one streaming overlap implementation.

### Equalizer

The eight band controls are labelled 86, 172, 345, 689 Hz, 1.4, 2.8, 6.9 and
17.2 kHz, plus master. Each permits −24 to +24 dB in 0.1 dB steps, and initial
values are zero. At 44.1 kHz, the knots are bins
`[0,8,16,32,64,128,256,640,1600,2048]`, with gains
`[g0,g0,g1,g2,g3,g4,g5,g6,g7,g7]`.

Interpolate linear amplitudes between knots, then multiply by the master gain.
Use a real-spectrum transform or apply identical gain to every conjugate pair,
up to and including the Nyquist bin. Controls labelled dB use the standard
`10**(dB/20)` consistently.

### Noise profile and reduction

Profile acquisition takes a separate maximum magnitude per bin and channel over
Hann windows stepped by 128 frames. Profiling uses only selected audio,
requires at least one complete 4096-frame window, and rejects nonfinite or
negative stored magnitudes. The profile stores the sample rate, FFT size and
window identity, and the editor refuses to apply an incompatible profile.

For each complex input bin Z, magnitude M and profile magnitude P:

```text
floor_gain = 10**(-attenuation_db/20)
bypass_level = (4096/4) * 10**(threshold_dbfs/20)
gain = 1                              if M > bypass_level
gain = max(floor_gain, 1-P/M)          otherwise, when M > 0
output_bin = Z*gain
```

Zero bins stay zero. The threshold is a strong-signal bypass. A magnitude equal
to the bypass level still gets reduction. The `4096/4` scale follows the
normalized PCM and Hann FFT representation above. Do not compare this value
with an unnormalized integer PCM spectrum. The defaults are 12 dB attenuation
and a −64 dBFS threshold.

Attenuation admits 0 to 24 dB, as in EAC. EAC's dialog has no threshold
control. OAC keeps the threshold as an explicit typed parameter with that
default. Removed-noise audition is the original minus the processed signal, and
unselected channels are zero. An optional export initializes both channels and
uses the normal validated output publication.

## Glitches, pops and interpolation

The glitch classifier examines five same-channel samples:

```text
prediction = trunc((2*x1 + 2*x3 - trunc(x0/2) - trunc(x4/2))/3)
threshold = trunc((abs(x0)+abs(x1)+abs(x3)+abs(x4))/2) + sensitivity
glitch = abs(prediction-x2) > threshold
```

The default sensitivity is 1024 sample units. The sensitivity control is
logarithmic, `trunc(10**(p/10))` for slider positions 10 to 40, which covers
about 10 to 10000. Higher thresholds remove fewer glitches. Opening and
cancelling the dialog keeps the actual threshold.

Removal scans channels separately. A positive classifier result at window
origin a starts a run, and three successive clean windows end it. If the third
clean window starts at t, endpoint b is t+3. Replace only `a < j < b` with
`x[a] + trunc((j-a)*(x[b]-x[a])/(b-a))`. Keep both endpoints. An unfinished
damaged tail stays unrepaired. Validate every context read, bound repairs to
the selection, and check cancellation during long runs.

Pop detection is read-only and returns suspected regions for
selection/audition. It uses 256-frame Hann spectra, 128-frame scan hops, and
four bands of 32 bins. Bin level is `20*log10(4*abs(Z[k])/256)`, with zero
amplitude replaced by 1e-13. Band means have a floor of −84 dB. A rise greater
than D/2 triggers refinement, which must establish a rise greater than D and a
return below the midpoint. Boundary refinement uses 8-frame steps and accepts
only widths strictly less than W. The defaults are D=6.0 and W=512 frames. The
control ranges are 0 to 24 dB and 0 to 1024 frames. Pop detection clamps
candidates to the file bounds, reports an exceeded result limit, and never
describes a candidate as verified damage.

Standalone interpolation bridges the samples immediately outside `[S,E)`. It
requires `S>0` and `E<file_frames`. With `L=E-S+1` and `k=frame-S+1`, it
computes `y=clip16(trunc(((L-k)*x[S-1]+k*x[E])/L))`. Apply it independently to
the enabled channels. A selection at a file edge has no two-sided
interpolation. Reject it with a useful message, because interpolating there
would read a container header as audio.

Smoothing has weights `[1,2,4,2,1]/10`. It reads immutable input, uses the
selection's own coordinates and extends explicitly at file edges. See
[extended effects](EXTENDED_EFFECTS.md#smoothing).

## Validation and remaining limits

The portable API is `core.editor.effects.render_effect(source, region, effect,
cancel, chunk_frames=...)`, where `source` implements `AudioSamples` and the
result yields only replacement stereo PCM. `Gain`, `Fade`, `Normalize`, `DC`,
`Reverse`, `Channels`, `Equalizer`, `NoiseReduction`, `Interpolate` and
`GlitchRepair` are immutable validated settings. Profile capture and pop
detection are separate read-only operations. The document owns atomic
replacement and undo. Pop results contain a frame range and a channel number.
They stay within the selection, and an exceeded result limit is an error.

EAC's EQ and noise-reduction output can guide scale, window placement and
filter shape. OAC's floating-point implementation does not aim to match it bit
for bit.

The glitch classifier and interpolation equations match EAC's output on
authored inputs, including channel masks.

Native tests should establish flat-EQ identity, known tone gains, noise-profile
channel separation, zero-reduction identity, clipping, short selections,
selection/file boundaries, chunk-size independence, cancellation and exact
undo. Agreement with EAC's output does not establish those guarantees.
