"""Real frequency data from Qt's decoded audio buffers (not a timer animation)."""

import time

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtMultimedia import QAudioFormat

_np = None


def _get_np():
    global _np
    if _np is None:
        import numpy as np
        _np = np
    return _np


class SpectrumAnalyzer(QObject):
    spectrum_ready = pyqtSignal(list, float)

    def __init__(self, parent=None, bands=44):
        super().__init__(parent)
        self.bands = bands
        self._last_frame = 0.0

    def analyze_samples(self, samples, sample_rate: int, channels: int = 1):
        np = _get_np()
        samples = np.asarray(samples, dtype=np.float32)
        if channels > 1:
            samples = samples[:len(samples) // channels * channels].reshape(-1, channels).mean(axis=1)
        if len(samples) < 32 or sample_rate <= 0:
            return [0.0] * self.bands, 0.0
        samples = samples[-2048:]
        count = len(samples)
        magnitudes = np.abs(np.fft.rfft(samples * np.hanning(count))) * 4.0 / count
        frequencies = np.fft.rfftfreq(count, 1.0 / sample_rate)
        edges = np.geomspace(35, min(16000, sample_rate / 2), self.bands + 1)
        values = []
        for left, right in zip(edges[:-1], edges[1:]):
            selected = magnitudes[(frequencies >= left) & (frequencies < right)]
            magnitude = float(selected.max()) if len(selected) else 0.0
            values.append(float(np.clip((20 * np.log10(max(magnitude, 1e-5)) + 60) / 60, 0, 1)))
        # A short decoder buffer can contain no FFT bin in this range. Its
        # bass is zero, not NaN (which also looks like a full-strength pulse).
        bass_bins = magnitudes[(frequencies >= 35) & (frequencies < 220)]
        bass = float(np.sqrt(np.mean(np.square(bass_bins)))) if len(bass_bins) else 0.0
        return values, min(1.0, bass * 4)

    def on_audio_buffer(self, buffer):
        now = time.monotonic()
        if now - self._last_frame < 1 / 120 or not buffer.isValid():
            return
        self._last_frame = now
        np = _get_np()
        fmt = buffer.format()
        formats = {
            QAudioFormat.SampleFormat.UInt8: (np.uint8, 128.0),
            QAudioFormat.SampleFormat.Int16: (np.int16, 32768.0),
            QAudioFormat.SampleFormat.Int32: (np.int32, 2147483648.0),
            QAudioFormat.SampleFormat.Float: (np.float32, 1.0),
        }
        if fmt.sampleFormat() not in formats:
            return
        dtype, scale = formats[fmt.sampleFormat()]
        pointer = buffer.constData()
        raw = pointer.asstring(buffer.byteCount())
        samples = np.frombuffer(raw, dtype=dtype).astype(np.float32)
        if dtype == np.uint8:
            samples -= 128
        samples /= scale
        values, bass = self.analyze_samples(samples, fmt.sampleRate(), fmt.channelCount())
        self.spectrum_ready.emit(values, bass)
