# Icon artwork

These SVG icons were drawn specifically for OpenAudioCopy. They use original
paths, a muted green/blue palette, and WAV/CMP/IMG/WRI format labels. They are
not extracted, traced, or converted from EAC's icons.

Keep icon dimensions and colors in the SVG sources. `ui/icons.py` loads them
through package resources, so the same assets work from an installed wheel.

The six `provider-*.svg` symbols use a 28-unit canvas and rounded strokes.
Provider marks use outlined lettering and distinct silhouettes so they remain
identifiable at toolbar and menu sizes, including the disabled state:

- MusicBrainz: MB inside a two-tone brain, in muted violet and ochre.
- AccurateRip: AR on a green disc with a check mark.
- CUETools DB: CU inside a blue database cylinder.
- freedb: a lowercase fdb wordmark in olive.
- GD3: GD3 on a blue document with a folded corner.
- Local library: the existing green books symbol.

All marks are original vector paths, with no font dependencies, raster images,
external artwork, or EAC resources. The colors stay within the application's
muted palette; provider identity also comes from the lettering and shape.
Provider availability controls the menu entries separately from their artwork.

`submit.svg`, the transport row's Submit CD Information button, is an
original outbox with an upward arrow in the same stroke style.

The small `chevron-down.svg` uses the same stroke color for the separate provider
button. Both halves use native toolbar button painting and full-height hit areas.

`openaudiocopy.svg` is the application logo's editable master. Application
startup sets it as the default window and macOS Dock icon. Exported PNG, ICO,
and ICNS versions live in the repository's `assets/branding/` directory.
