"""Qt input adapter. Device objects and reads stay on the capture thread."""

from PySide6.QtCore import QIODevice
from PySide6.QtMultimedia import (
    QAudioDevice,
    QAudioFormat,
    QAudioSource,
    QMediaDevices,
    QtAudio,
)

from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.core.recording.model import InputDevice


def qt_format(format: PcmFormat) -> QAudioFormat:
    result = QAudioFormat()
    result.setSampleRate(format.sample_rate)
    result.setChannelCount(format.channels)
    result.setSampleFormat(
        QAudioFormat.SampleFormat.Int16
        if format.bits_per_sample == 16
        else QAudioFormat.SampleFormat.Int32
    )
    return result


def supported_formats(device: QAudioDevice) -> tuple[PcmFormat, ...]:
    rates = sorted(
        {
            8000,
            16000,
            22050,
            32000,
            44100,
            48000,
            88200,
            96000,
            192000,
            device.preferredFormat().sampleRate(),
        }
    )
    formats = []
    for rate in rates:
        if not 8000 <= rate <= 192000:
            continue
        for channels in (2, 1):
            for bits in (16, 32):
                format = PcmFormat(rate, channels, bits)
                if device.isFormatSupported(qt_format(format)):
                    formats.append(format)
    return tuple(formats)


def input_devices() -> tuple[InputDevice, ...]:
    return tuple(
        InputDevice(
            device.id().data().hex(), device.description(), supported_formats(device)
        )
        for device in QMediaDevices.audioInputs()
    )


class QtPcmInput:
    def __init__(self) -> None:
        self.source: QAudioSource | None = None
        self.device: QIODevice | None = None
        self.media: QMediaDevices | None = None
        self.identifier = ""
        self._error = ""
        self._closing = False
        self._active = False

    def open(self, identifier: str, format: PcmFormat) -> None:
        device = next(
            (
                d
                for d in QMediaDevices.audioInputs()
                if d.id().data().hex() == identifier
            ),
            None,
        )
        if device is None:
            raise ValueError("The selected recording input is unavailable")
        requested = qt_format(format)
        if not device.isFormatSupported(requested):
            raise ValueError("This input does not support the selected PCM format")
        self.identifier = identifier
        self.media = QMediaDevices()
        self.media.audioInputsChanged.connect(self._devices_changed)
        self.source = QAudioSource(device, requested)
        self.source.setBufferFrameCount(format.sample_rate // 2)
        self.source.setVolume(1.0)
        self.source.stateChanged.connect(self._state_changed)
        self.device = self.source.start()
        self._check()
        if self.device is None or self.source.format() != requested:
            raise OSError("The recording input could not open in the requested format")

    def _devices_changed(self) -> None:
        if not any(
            d.id().data().hex() == self.identifier for d in QMediaDevices.audioInputs()
        ):
            self._error = "The recording input was disconnected"

    def _state_changed(self, state: QtAudio.State) -> None:
        if self._closing:
            return
        if state == QtAudio.State.ActiveState:
            self._active = True
        elif state == QtAudio.State.IdleState and self._active:
            # Qt documents input Idle after Active as a full capture ring with
            # dropped data. Resuming later does not make that recording complete.
            self._error = "The input buffer overflowed; audio was lost"
        elif state == QtAudio.State.StoppedState:
            self._error = "The recording input stopped unexpectedly"

    def _check(self) -> None:
        if self._error:
            raise OSError(self._error)
        if self.source is not None and self.source.error() != QtAudio.Error.NoError:
            raise OSError(f"Recording input failed ({self.source.error().name})")

    def available_bytes(self) -> int:
        self._check()
        assert self.source is not None and self.device is not None
        return self.source.bytesAvailable()

    def read(self, maximum: int) -> bytes:
        count = min(maximum, self.available_bytes())
        if count <= 0:
            return b""
        assert self.device is not None
        data = bytes(self.device.read(count).data())
        if not data and count:
            raise OSError("The recording input returned no available audio")
        return data

    def close(self) -> None:
        self._closing = True
        if self.source is not None:
            self.source.stop()
            self.source.deleteLater()
        if self.media is not None:
            self.media.deleteLater()
        self.source = None
        self.device = None
        self.media = None
