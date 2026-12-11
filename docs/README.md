# Developer documentation

These documents describe how OpenAudioCopy works and how it matches Exact Audio
Copy. The user manual is on the [website](https://openaudiocopy.org/docs/).

## Architecture

How the code is divided, and how settings and saved work are stored.

- [Core architecture](architecture/CORE.md)
- [Hardware core](architecture/HARDWARE.md)
- [Native persistence and one-way import](architecture/PERSISTENCE.md)
- [Native JSON formats](architecture/JSON_FORMATS.md)
- [Audio performance](architecture/PERFORMANCE.md)
- [Settings and automatic workflows](architecture/AUTOMATIC_WORKFLOWS.md)

## Drives

Drive setup, feature detection, speed control and reading at the disc's edges.

- [Configuration wizard](drives/SETUP.md)
- [Drive detection and saved settings](drives/DETECTION.md)
- [Read commands](drives/READ_COMMANDS.md)
- [Drive-speed control](drives/SPEED.md)
- [Drive speed, spin-up and recovery](drives/SPEED_REFERENCE.md)
- [Cache-aware hardware reads](drives/CACHE_READING.md)
- [Disc-edge overreading](drives/OVERREADING.md)
- [Disc-edge reading reference](drives/OVERREADING_REFERENCE.md)
- [Disc changes and tray control](drives/MEDIA_LIFECYCLE.md)
- [Read limits and drive cooling](drives/READ_SCHEDULING.md)

## Extraction

Reading audio from a CD, finding its gaps and indices, and writing the log.

- [Secure extraction](extraction/SECURE_EXTRACTION.md)
- [Test & Copy and extraction logs](extraction/TEST_COPY.md)
- [Testing and extraction window](extraction/TEST_FLOW.md)
- [Range and index-based extraction](extraction/RANGE_EXTRACTION.md)
- [Catalog excerpts and PCM processing](extraction/CATALOG_EXTRACTION.md)
- [Saved extractions](extraction/RESUMABLE_EXTRACTION.md)
- [Disc layout discovery](extraction/DISC_LAYOUT.md)
- [Gap-silence analysis and audition](extraction/GAP_SILENCE.md)
- [Hidden audio before track 1](extraction/HTOA.md)
- [CD pre-emphasis and de-emphasis](extraction/PRE_EMPHASIS.md)
- [Silence trimming and checksum coverage](extraction/SILENCE_TRIMMING.md)
- [Extraction logs](extraction/EXTRACTION_LOGS.md)

## Verification

AccurateRip and CUETools DB checks, CTDB repair, and checks of saved rips.

- [Drive offsets and online verification](verification/ONLINE_VERIFICATION.md)
- [AccurateRip extraction-log results](verification/ACCURATERIP_LOGS.md)
- [AccurateRip pressing offsets](verification/ACCURATERIP_PRESSINGS.md)
- [CUETools DB verification](verification/CTDB.md)
- [CTDB log reporting](verification/CTDB_LOG_REFERENCE.md)
- [CTDB repair](verification/CTDB_REPAIR.md)
- [Verify and repair saved rips](verification/SAVED_RIPS.md)
- [Native checksum results and EAC import rules](verification/EAC_CHECKSUMS.md)
- [AccurateRip and CTDB submission research](verification/SUBMISSIONS_RESEARCH.md)

## Output

Audio files, images, CUE sheets, encoders, tags and playlists.

- [Audio images and CUE export](output/AUDIO_OUTPUT.md)
- [Encoding and output presets](output/ENCODING.md)
- [MP3 encoding and decoding](output/MP3.md)
- [ALAC and Opus](output/ALAC_OPUS.md)
- [Peak analysis and normalization](output/NORMALIZATION.md)
- [ReplayGain](output/REPLAYGAIN.md)
- [Extraction playlists](output/PLAYLISTS.md)
- [Disc identifiers in CUE output](output/DISC_METADATA_OUTPUT.md)

## Metadata

Album information, CD-Text and the disc library.

- [Metadata, artwork and output naming](metadata/METADATA.md)
- [CD-Text and disc identifiers](metadata/DISC_METADATA.md)
- [Library management and batch metadata lookup](metadata/LIBRARY.md)

## Writing

Burning and copying audio CDs, write offsets and disc labels.

- [Audio CD writing](writing/CD_WRITING.md)
- [CD writing backends](writing/BACKENDS.md)
- [CD writing physical test checklist](writing/TEST_CHECKLIST.md)
- [CD copying and writer-offset calibration](writing/COPYING_AND_CALIBRATION.md)
- [TAO image gap removal](writing/TAO_IMAGES.md)
- [Disc labels](writing/DISC_LABELS.md)

## File tools

Commands that work on audio files already on the computer.

- [Standalone audio-file conversion](tools/FILE_CONVERSION.md)
- [Batch tag editing and renaming](tools/FILE_TAGGING.md)
- [CUE import and image splitting](tools/CUE_SPLITTING.md)
- [Audio-file comparison](tools/AUDIO_COMPARISON.md)
- [Audio recording and loop recording](tools/RECORDING.md)
- [Playback and audition](tools/PLAYBACK.md)

## Audio editor

The WAV editor, its effects and its spectrogram.

- [Audio editing and spectral inspection](editor/AUDIO_EDITOR.md)
- [Audio editor algorithm reference](editor/REFERENCE.md)
- [Smoothing, delay effects and waveform replacement](editor/EXTENDED_EFFECTS.md)
- [Noise profiles and removed-noise audio](editor/NOISE_TOOLS.md)
- [Clipboard mixing, template replacement and peak ranges](editor/SEARCH_MIX.md)
- [Spectrogram and waveform analysis](editor/SPECTROGRAM.md)

## Interface

Window layouts compared with EAC, keyboard shortcuts and the parity audit.

- [UI reference and verification](ui/REFERENCE.md)
- [Extraction and disc-utility UI baseline](ui/BASELINE_EXTRACTION.md)
- [Metadata and library UI baseline](ui/BASELINE_METADATA.md)
- [CD writing UI baseline](ui/BASELINE_WRITING.md)
- [Recording, copying and calibration UI baseline](ui/BASELINE_RECORDING.md)
- [File-tool UI baseline](ui/BASELINE_FILE_TOOLS.md)
- [Editor UI baseline](ui/BASELINE_EDITOR.md)
- [Keyboard shortcuts](ui/KEYBOARD_SHORTCUTS.md)
- [Beginner mode](ui/BEGINNER_MODE.md)
- [EAC parity audit](ui/EAC_PARITY_AUDIT.md)

## Development

Building packages and testing without a drive.

- [Application packaging](development/PACKAGING.md)
- [Native code checks](development/NATIVE_CODE.md)
- [Virtual CD workspace](development/VIRTUAL_DISC.md)

[Acknowledgements](ACKNOWLEDGEMENTS.md) lists the sources that the About window
credits.
