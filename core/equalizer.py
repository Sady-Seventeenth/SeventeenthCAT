"""Streaming ten-band EQ over Qt's decoded PCM, with no external audio process.

NumPy overlap-save convolution keeps processing independent of network/decoder
work. The normal QMediaPlayer output is bypassed only while the EQ is enabled;
processed PCM goes to QAudioSink and also drives the existing real visualizer.
"""

import logging
import math
import time

from PyQt6.QtCore import QObject, QTimer, QByteArray, Qt, pyqtSignal
from PyQt6.QtMultimedia import QAudio, QAudioBuffer, QAudioFormat, QAudioSink, QMediaDevices

logger = logging.getLogger(__name__)

_np = None


def _get_np():
    global _np
    if _np is None:
        import numpy as np
        _np = np
    return _np


EQ_FREQUENCIES = (31.25, 62.5, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_LABELS = ("31", "63", "125", "250", "500", "1k", "2k", "4k", "8k", "16k")
EQ_PRESETS = {
    "flat": {"name": "Без окраски", "bands": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]},
    "bass_boost": {"name": "Бассбуст", "bands": [7, 6, 4, 2, 0, -1, -1, 0, 1, 1]},
    "vocal": {"name": "Вокал", "bands": [-4, -3, -2, -1, 1, 3, 4, 3, 1, 0]},
    "rock": {"name": "Рок", "bands": [4, 3, 2, 0, -1, -2, 1, 3, 4, 3]},
    "pop": {"name": "Поп", "bands": [-1, 1, 2, 3, 2, 0, -1, -1, 1, 2]},
    "electronic": {"name": "Электроника", "bands": [5, 4, 2, 0, -2, -1, 1, 3, 4, 3]},
    "jazz": {"name": "Джаз", "bands": [2, 2, 1, 1, 0, -1, 1, 2, 2, 1]},
    "classical": {"name": "Классика", "bands": [1, 1, 0, 0, -1, -1, 0, 1, 2, 2]},
}


def _gain(value):
    try:
        value = float(value)
        return round(max(-12.0, min(12.0, value)), 1) if math.isfinite(value) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def normalize_equalizer(settings=None):
    settings = settings if isinstance(settings, dict) else {}
    bands = settings.get("bands", [])
    bands = bands if isinstance(bands, (list, tuple)) else []
    preset = settings.get("preset", "flat")
    return {
        "enabled": bool(settings.get("enabled", False)),
        "preset": preset if isinstance(preset, str) and preset in {*EQ_PRESETS, "custom"} else "custom",
        "bands": [_gain(bands[i]) if i < len(bands) else 0.0 for i in range(10)],
        "preamp": _gain(settings.get("preamp", 0)),
        "auto_headroom": bool(settings.get("auto_headroom", True)),
    }


class EqualizerDSP:
    """Linear-phase FIR, independent channel history and click-free curve changes."""
    TAPS = 1025

    def __init__(self, settings=None):
        self.settings = normalize_equalizer(settings)
        self._rate = 0
        self._channels = 0
        self._history = None
        self._kernel = self._old_kernel = None
        self._transforms = {}
        self._fade_position = 0
        self._fade_frames = 1

    def reset(self):
        self._history = None
        self._old_kernel = None
        self._fade_position = 0
        self._transforms.clear()

    def set_settings(self, settings):
        settings = normalize_equalizer(settings)
        changed = any(settings[key] != self.settings[key] for key in ("bands", "preamp", "auto_headroom"))
        self.settings = settings
        if changed and self._rate:
            previous = self._kernel
            if self._old_kernel is not None:
                fraction = min(1.0, self._fade_position / self._fade_frames)
                previous = self._old_kernel * (1 - fraction) + self._kernel * fraction
            self._old_kernel = previous
            self._kernel = self._make_kernel(self._rate)
            self._fade_position = 0
            self._fade_frames = max(1, round(self._rate * 0.06))
            self._transforms.clear()

    def _make_kernel(self, sample_rate):
        np = _get_np()
        # Evaluate real peaking-EQ curves, then window their symmetric impulse.
        # A 1025-tap kernel cuts fallback latency from ~43 ms to ~10.6 ms at 48 kHz.
        size = 16384
        omega = 2 * np.pi * np.fft.rfftfreq(size, 1 / sample_rate) / sample_rate
        z = np.exp(-1j * omega)
        response = np.ones(len(z), dtype=np.float64)
        for frequency, gain in zip(EQ_FREQUENCIES, self.settings["bands"]):
            if abs(gain) < 0.01 or frequency >= sample_rate * 0.48:
                continue
            center = 2 * math.pi * frequency / sample_rate
            amplitude = 10 ** (gain / 40)
            alpha = math.sin(center) / (2 * 1.35)
            cosine = math.cos(center)
            numerator = (1 + alpha * amplitude) - 2 * cosine * z + (1 - alpha * amplitude) * z * z
            denominator = (1 + alpha / amplitude) - 2 * cosine * z + (1 - alpha / amplitude) * z * z
            response *= np.abs(numerator / denominator)
        response *= 10 ** (self.settings["preamp"] / 20)
        if self.settings["auto_headroom"]:
            response /= max(1.0, float(response.max()))
        impulse = np.fft.fftshift(np.fft.irfft(response, n=size))
        half = self.TAPS // 2
        return impulse[size // 2 - half:size // 2 + half + 1] * np.kaiser(self.TAPS, 5.0)

    def process(self, samples, sample_rate, channels):
        np = _get_np()
        flat = np.asarray(samples, dtype=np.float32).ravel()
        channels = max(1, int(channels))
        if channels > 1 and len(flat) % channels:
            # A truncated decoder buffer must not fail the whole equalizer.
            flat = flat[:len(flat) - (len(flat) % channels)]
        frames = flat.reshape(-1, channels)
        if not len(frames):
            return frames
        if sample_rate != self._rate or channels != self._channels or self._kernel is None:
            self._rate, self._channels = sample_rate, channels
            self._kernel = self._make_kernel(sample_rate)
            self.reset()
        if self._history is None:
            self._history = np.zeros((self.TAPS - 1, channels), dtype=np.float32)
        combined = np.concatenate((self._history, frames), axis=0)
        fft_size = 1 << (len(combined) - 1).bit_length()
        transformed = np.fft.rfft(combined, n=fft_size, axis=0)

        def convolve(kernel, key):
            cache_key = (fft_size, key)
            if cache_key not in self._transforms:
                self._transforms[cache_key] = np.fft.rfft(kernel, n=fft_size)[:, None]
            output = np.fft.irfft(transformed * self._transforms[cache_key], n=fft_size, axis=0)
            return output[self.TAPS - 1:self.TAPS - 1 + len(frames)]

        output = convolve(self._kernel, "new")
        if self._old_kernel is not None:
            blend = np.clip((self._fade_position + np.arange(len(frames))) / self._fade_frames, 0, 1)[:, None]
            output = convolve(self._old_kernel, "old") * (1 - blend) + output * blend
            self._fade_position += len(frames)
            if self._fade_position >= self._fade_frames:
                self._old_kernel = None
                self._transforms = {key: value for key, value in self._transforms.items() if key[1] == "new"}
        self._history = combined[-(self.TAPS - 1):].copy()
        return np.clip(np.nan_to_num(output), -1.0, 1.0).astype(np.float32)


def _decode(buffer):
    np = _get_np()
    fmt = buffer.format()
    formats = {
        QAudioFormat.SampleFormat.UInt8: (np.uint8, 128.0),
        QAudioFormat.SampleFormat.Int16: (np.int16, 32768.0),
        QAudioFormat.SampleFormat.Int32: (np.int32, 2147483648.0),
        QAudioFormat.SampleFormat.Float: (np.float32, 1.0),
    }
    dtype, scale = formats[fmt.sampleFormat()]
    samples = np.frombuffer(buffer.constData().asstring(buffer.byteCount()), dtype=dtype).astype(np.float32)
    if dtype == np.uint8:
        samples -= 128
    return samples / scale


def _encode(samples, fmt):
    np = _get_np()
    samples = np.clip(samples, -1, 1)
    if fmt.sampleFormat() == QAudioFormat.SampleFormat.Float:
        return samples.astype(np.float32).tobytes()
    if fmt.sampleFormat() == QAudioFormat.SampleFormat.Int16:
        return np.clip(np.rint(samples * 32768), -32768, 32767).astype(np.int16).tobytes()
    if fmt.sampleFormat() == QAudioFormat.SampleFormat.Int32:
        return np.clip(np.rint(samples.astype(np.float64) * 2147483648), -2147483648, 2147483647).astype(np.int32).tobytes()
    return np.clip(np.rint(samples * 128 + 128), 0, 255).astype(np.uint8).tobytes()


class EqualizerOutput(QObject):
    error = pyqtSignal(str)

    def __init__(self, original_output, settings=None, parent=None):
        super().__init__(parent)
        self.original_output = original_output
        self.settings = normalize_equalizer(settings)
        self.dsp = EqualizerDSP(self.settings)
        self._sink = self._io = None
        self._device_id = None
        self._pending = bytearray()
        self._failed = False
        self._suspended = False
        self._closed = False
        self._volume = original_output.volume()
        self._last_buffer_at = 0.0
        self._drain_timer = QTimer(self)
        self._drain_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._drain_timer.setInterval(5)
        self._drain_timer.timeout.connect(self._drain)
        self.devices = QMediaDevices(self)
        self.devices.audioOutputsChanged.connect(self._on_devices_changed)
        # Start unmuted: the original output stays audible until the equalizer
        # sink actually starts. Muting here makes a non-delivering backend
        # produce permanent silence with no error.
        self.original_output.setMuted(False)

    @staticmethod
    def preferred_format():
        return QMediaDevices.defaultAudioOutput().preferredFormat()

    def set_settings(self, settings):
        was_enabled = self.settings["enabled"]
        was_failed = self._failed
        self.settings = normalize_equalizer(settings)
        self._failed = False
        self.dsp.set_settings(self.settings)
        if not self.settings["enabled"] or not was_enabled or was_failed:
            self.reset()
        if self.settings["enabled"]:
            self._last_buffer_at = time.monotonic()
        if self._sink is None:
            self.original_output.setMuted(False)
        else:
            self.original_output.setMuted(True)

    def set_volume(self, volume):
        self._volume = max(0.0, min(1.0, float(volume)))
        if self._sink:
            self._sink.setVolume(self._volume)

    def _restore_direct_output(self):
        """Rebind the direct QAudioOutput to the current default device and unmute."""
        try:
            device = QMediaDevices.defaultAudioOutput()
            if not device.isNull():
                self.original_output.setDevice(device)
        except Exception:
            logger.debug("Failed to rebind direct QAudioOutput device", exc_info=True)
        self.original_output.setVolume(self._volume)
        self.original_output.setMuted(False)

    def reset(self, retry=False):
        self._release_sink()
        self.dsp.reset()
        self._suspended = False
        self._last_buffer_at = time.monotonic()
        if retry:
            self._failed = False
        # Never mute here: the sink is gone, so the platform output must stay
        # audible until the replacement sink reports a successful start.
        self.original_output.setMuted(False)

    def flush(self):
        """Drop buffered PCM and filter history for a seek, keeping the sink."""
        self._drain_timer.stop()
        self._pending.clear()
        self.dsp.reset()
        self._suspended = False

    def buffer_age(self):
        if not self._last_buffer_at:
            return float("inf")
        return time.monotonic() - self._last_buffer_at

    def force_fallback(self):
        """Disable processing when the platform never delivers PCM buffers."""
        self._fail()

    def pause(self):
        self._suspended = True
        self._drain_timer.stop()
        if self._sink:
            self._sink.suspend()

    def resume(self):
        self._suspended = False
        self._last_buffer_at = time.monotonic()
        if self._sink:
            self._sink.resume()
        if self._pending:
            self._drain_timer.start()

    def _release_sink(self):
        self._drain_timer.stop()
        self._pending.clear()
        sink, self._sink = self._sink, None
        self._io = None
        if sink:
            sink.reset()  # Never block GUI shutdown draining an old track.
            sink.deleteLater()

    def _fail(self):
        if self._failed or self._closed:
            return
        self._failed = True
        self._release_sink()
        self.dsp.reset()
        self._restore_direct_output()
        self.error.emit("Не удалось открыть аудиовыход эквалайзера. Музыка продолжает играть без обработки; попробуй включить эквалайзер заново.")

    def _on_devices_changed(self):
        if not self._closed:
            self._restore_direct_output()
            self.reset(retry=True)

    def _ensure_sink(self, fmt):
        device = QMediaDevices.defaultAudioOutput()
        if self._sink and self._sink.format() == fmt and self._device_id == device.id():
            return True
        self._release_sink()
        if device.isNull() or not device.isFormatSupported(fmt):
            self._fail()
            return False
        self._sink = QAudioSink(device, fmt, self)
        self._device_id = device.id()
        self._sink.setBufferSize(fmt.bytesForDuration(120000))
        self._sink.setVolume(self._volume)
        self._sink.stateChanged.connect(lambda state, sink=self._sink: self._on_sink_state(sink, state))
        self._io = self._sink.start()
        if self._io is None or self._sink.error() != QAudio.Error.NoError:
            self._fail()
            return False
        self.original_output.setMuted(True)
        return True

    def _on_sink_state(self, sink, state):
        if self._sink is sink and state == QAudio.State.StoppedState and sink.error() != QAudio.Error.NoError:
            # Leave the platform's stateChanged callback before releasing it.
            QTimer.singleShot(0, lambda failed=sink: self._fail_current_sink(failed))

    def _fail_current_sink(self, sink):
        if not self._closed and self._sink is sink and sink.error() != QAudio.Error.NoError:
            self._fail()

    def process_buffer(self, buffer):
        if self._closed or self._failed or not self.settings["enabled"] or self._suspended or not buffer.isValid():
            return buffer
        self._last_buffer_at = time.monotonic()
        fmt = buffer.format()
        if not self._ensure_sink(fmt):
            return buffer
        try:
            samples = self.dsp.process(_decode(buffer), fmt.sampleRate(), fmt.channelCount())
            raw = _encode(samples, fmt)
        except Exception:
            logger.exception("Equalizer buffer processing failed")
            self._fail()
            return buffer
        self._pending.extend(raw)
        # Two independent platform clocks must not accumulate seconds of stale
        # PCM. Keep pending data frame-aligned and bounded after stalls/seeks.
        limit = fmt.bytesForDuration(500000)
        if len(self._pending) > limit:
            discard = len(self._pending) - fmt.bytesForDuration(250000)
            discard -= discard % fmt.bytesPerFrame()
            del self._pending[:discard]
        self._drain()
        if self._pending:
            self._drain_timer.start()
        return QAudioBuffer(QByteArray(raw), fmt, buffer.startTime())

    def _drain(self):
        if self._closed or self._suspended or not self._sink or not self._io:
            self._drain_timer.stop()
            return
        frame_size = self._sink.format().bytesPerFrame()
        count = min(len(self._pending), self._sink.bytesFree())
        count -= count % frame_size
        if count:
            written = self._io.write(bytes(self._pending[:count]))
            if written < 0:
                self._fail()
                return
            del self._pending[:written]
        if not self._pending:
            self._drain_timer.stop()

    def finish(self):
        """Flush the short FIR tail before advancing a normally finished track."""
        if not self._sink or self._failed or self._suspended or not self.settings["enabled"]:
            return 0
        np = _get_np()
        fmt = self._sink.format()
        tail = self.dsp.process(np.zeros((self.dsp.TAPS - 1, fmt.channelCount()), dtype=np.float32),
                                fmt.sampleRate(), fmt.channelCount())
        self._pending.extend(_encode(tail, fmt))
        self._drain()
        if self._pending:
            self._drain_timer.start()
        buffered = len(self._pending) + max(0, self._sink.bufferSize() - self._sink.bytesFree())
        return math.ceil(fmt.durationForBytes(buffered) / 1000) + 15

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.reset()
