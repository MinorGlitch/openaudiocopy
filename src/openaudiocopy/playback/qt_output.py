"""Qt Multimedia adapter. All methods run in the dedicated output thread."""

from PySide6.QtCore import QIODevice
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio


class QtPcmOutput:
    def __init__(self) -> None:
        self.sink: QAudioSink | None = None
        self.device: QIODevice | None = None
        self.written = 0
        self._identifier = ""
        self._removed = False
        self.media: QMediaDevices | None = None

    def open(self, device_id: str, volume: float) -> None:
        device = QMediaDevices.defaultAudioOutput()
        if device_id:
            device = next(
                (
                    d
                    for d in QMediaDevices.audioOutputs()
                    if d.id().data().hex() == device_id
                ),
                device,
            )
            if device.id().data().hex() != device_id:
                raise ValueError("The selected audio output is no longer available")
        if device.isNull():
            raise ValueError("No audio output device is available")

        audio_format = QAudioFormat()
        audio_format.setSampleRate(44100)
        audio_format.setChannelCount(2)
        audio_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(audio_format):
            raise ValueError("This output does not support stereo 44.1 kHz audio")

        self._identifier = device.id().data().hex()
        self._removed = False
        self.media = QMediaDevices()
        self.media.audioOutputsChanged.connect(self._outputs_changed)
        self.sink = QAudioSink(device, audio_format)
        self.sink.setBufferFrameCount(4410)
        self.sink.setVolume(volume)
        self.device = self.sink.start()
        self.written = 0
        self._check()
        if self.device is None:
            raise ValueError("Could not start the audio output")

    def _outputs_changed(self) -> None:
        self._removed = not any(
            d.id().data().hex() == self._identifier
            for d in QMediaDevices.audioOutputs()
        )

    def _check(self) -> None:
        if self._removed:
            raise OSError("The audio output was disconnected")
        if (
            self.device is not None
            and self.sink is not None
            and self.sink.state() == QtAudio.State.StoppedState
        ):
            raise OSError("Audio output stopped")
        if self.sink is not None and self.sink.error() not in (
            QtAudio.Error.NoError,
            QtAudio.Error.UnderrunError,
        ):
            raise OSError(f"Audio output stopped ({self.sink.error().name})")

    def write(self, pcm: bytes) -> int:
        self._check()
        assert self.sink is not None and self.device is not None
        count = min(len(pcm), self.sink.bytesFree()) // 4 * 4
        if not count:
            return 0
        written = self.device.write(pcm[:count])
        if written < 0 or written % 4:
            raise OSError("Audio output rejected a PCM frame")
        self.written += written // 4
        return written

    def position(self) -> int:
        self._check()
        if self.sink is None:
            return 0
        return min(self.written, self.sink.processedUSecs() * 44100 // 1_000_000)

    def drained(self) -> bool:
        self._check()
        assert self.sink is not None
        return self.sink.state() == QtAudio.State.IdleState

    def volume(self, value: float) -> None:
        if self.sink is not None:
            self.sink.setVolume(value)

    def close(self) -> None:
        if self.sink is not None:
            # stop() drains synchronously on some platforms. reset() discards.
            self.sink.reset()
            self.sink.deleteLater()
        self.device = None
        self.sink = None
        if self.media is not None:
            self.media.deleteLater()
            self.media = None
