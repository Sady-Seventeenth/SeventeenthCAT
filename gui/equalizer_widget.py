"""Native EQ controls: live sound changes, debounced persistence and safe scrolling."""

from PyQt6.QtCore import Qt, QTimer, QSignalBlocker
from PyQt6.QtWidgets import QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QPushButton

from core.config import load_config, update_config
from core.equalizer import EQ_LABELS, EQ_PRESETS, normalize_equalizer
from .components import WheelSafeComboBox, WheelSafeSlider, repolish


class EqualizerWidget(QFrame):
    def __init__(self, audio_player=None, parent=None):
        super().__init__(parent)
        self.setObjectName("SettingsCard")
        self.audio_player = audio_player
        self._closed = False
        self._error = ""
        self._settings = normalize_equalizer(audio_player.get_equalizer() if audio_player else load_config().get("equalizer"))
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.timeout.connect(self._apply)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save)

        column = QVBoxLayout(self)
        column.setContentsMargins(16, 14, 16, 14)
        column.setSpacing(10)
        heading = QLabel("Эквалайзер")
        heading.setObjectName("SectionTitle")
        column.addWidget(heading)
        self.chk_enabled = QCheckBox("Включить эквалайзер")
        self.chk_enabled.setToolTip("Обработка самого звука из Яндекс Музыки, SoundCloud и локальных файлов")
        column.addWidget(self.chk_enabled)

        presets_row = QHBoxLayout()
        presets_row.setSpacing(8)
        presets_row.addWidget(QLabel("Пресет"))
        self.combo_presets = WheelSafeComboBox()
        self.combo_presets.setAccessibleName("Пресет эквалайзера")
        for key, preset in EQ_PRESETS.items():
            self.combo_presets.addItem(preset["name"], key)
        self.combo_presets.addItem("Ручная настройка", "custom")
        presets_row.addWidget(self.combo_presets, 1)
        self.btn_reset = QPushButton("Сбросить")
        self.btn_reset.setToolTip("Обнулить полосы и предусиление; другие настройки плеера не изменяются")
        presets_row.addWidget(self.btn_reset)
        column.addLayout(presets_row)

        bands_row = QHBoxLayout()
        bands_row.setSpacing(4)
        scale_column = QVBoxLayout()
        units = self._label("дБ", "EqualizerFrequency")
        scale_column.addWidget(units)
        scale = QWidget()
        scale.setFixedSize(28, 146)
        scale_layout = QVBoxLayout(scale)
        scale_layout.setContentsMargins(0, 4, 0, 4)
        scale_layout.setSpacing(0)
        for index, text in enumerate(("+12", "0", "−12")):
            if index:
                scale_layout.addStretch()
            scale_layout.addWidget(self._label(text, "EqualizerFrequency"))
        scale_column.addWidget(scale)
        scale_column.addWidget(self._label("Гц", "EqualizerFrequency"))
        bands_row.addLayout(scale_column)
        self.sliders = []
        self.value_labels = []
        for index, frequency in enumerate(EQ_LABELS):
            band = QVBoxLayout()
            band.setSpacing(4)
            value_label = self._label("0.0", "EqualizerValue")
            band.addWidget(value_label)
            slider = WheelSafeSlider(Qt.Orientation.Vertical)
            slider.setFixedSize(32, 146)
            slider.setProperty("centered", True)
            slider.setRange(-120, 120)
            slider.setSingleStep(1)
            slider.setPageStep(10)
            slider.setAccessibleName(f"Эквалайзер: {frequency} Гц, усиление в десятых долях дБ")
            band.addWidget(slider, alignment=Qt.AlignmentFlag.AlignHCenter)
            band.addWidget(self._label(frequency, "EqualizerFrequency"))
            bands_row.addLayout(band, 1)
            self.sliders.append(slider)
            self.value_labels.append(value_label)
        column.addLayout(bands_row)

        preamp_row = QHBoxLayout()
        preamp_row.setSpacing(10)
        preamp_row.addWidget(QLabel("Предусиление"))
        self.slider_preamp = WheelSafeSlider()
        self.slider_preamp.setProperty("centered", True)
        self.slider_preamp.setRange(-120, 120)
        self.slider_preamp.setPageStep(10)
        self.slider_preamp.setAccessibleName("Предусиление эквалайзера в десятых долях дБ")
        preamp_row.addWidget(self.slider_preamp, 1)
        self.preamp_value = self._label("0.0 дБ", "EqualizerValue")
        self.preamp_value.setFixedWidth(68)
        preamp_row.addWidget(self.preamp_value)
        column.addLayout(preamp_row)
        self.chk_headroom = QCheckBox("Защита от перегруза — автоматический запас")
        self.chk_headroom.setToolTip("При усилении полос автоматически уменьшает общий уровень, чтобы избежать искажений")
        column.addWidget(self.chk_headroom)
        self.status = QLabel()
        self.status.setObjectName("ServiceStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.status)

        self._sync_controls(self._settings)
        self.chk_enabled.toggled.connect(self._flush)
        self.chk_headroom.toggled.connect(self._flush)
        self.combo_presets.activated.connect(self._select_preset)
        self.btn_reset.clicked.connect(self._reset)
        for slider in [*self.sliders, self.slider_preamp]:
            slider.valueChanged.connect(self._manual_change)
            slider.sliderReleased.connect(self._flush)
        if audio_player:
            audio_player.equalizer_changed.connect(self._sync_controls)
            audio_player.equalizer_error.connect(self._on_error)

    @staticmethod
    def _label(text, name):
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setMinimumWidth(0)
        return label

    def _values(self):
        return normalize_equalizer({
            "enabled": self.chk_enabled.isChecked(), "preset": self.combo_presets.currentData(),
            "bands": [slider.value() / 10 for slider in self.sliders],
            "preamp": self.slider_preamp.value() / 10, "auto_headroom": self.chk_headroom.isChecked(),
        })

    def _sync_controls(self, settings):
        if self._closed:
            return
        self._error = ""
        self._settings = normalize_equalizer(settings)
        widgets = [self.chk_enabled, self.combo_presets, self.chk_headroom, *self.sliders, self.slider_preamp]
        blockers = [QSignalBlocker(widget) for widget in widgets]
        self.chk_enabled.setChecked(self._settings["enabled"])
        self.combo_presets.setCurrentIndex(self.combo_presets.findData(self._settings["preset"]))
        self.chk_headroom.setChecked(self._settings["auto_headroom"])
        for slider, gain in zip(self.sliders, self._settings["bands"]):
            slider.setValue(round(gain * 10))
        self.slider_preamp.setValue(round(self._settings["preamp"] * 10))
        del blockers
        self._refresh_labels()

    def _refresh_labels(self):
        for slider, label, frequency in zip(self.sliders, self.value_labels, EQ_LABELS):
            gain = slider.value() / 10
            label.setText(f"{gain:+.1f}" if gain else "0.0")
            slider.setToolTip(f"{frequency} Гц · {gain:+.1f} дБ")
        gain = self.slider_preamp.value() / 10
        self.preamp_value.setText(f"{gain:+.1f} дБ" if gain else "0.0 дБ")
        self.slider_preamp.setToolTip(f"Предусиление: {gain:+.1f} дБ")
        enabled = self.chk_enabled.isChecked()
        message = (f"Обработка включена · {self.combo_presets.currentText()}. Изменения слышны сразу."
                   if enabled else "Эквалайзер выключен. Кривая сохранена; включи обработку, чтобы услышать её.")
        if enabled and not self.chk_headroom.isChecked():
            message += " Защита отключена: сильное усиление может искажать звук."
        self.status.setText(self._error or message)
        self.status.setProperty("state", "error" if self._error else "ok" if enabled else "")
        repolish(self.status)

    def _manual_change(self, *args):
        if self._closed:
            return
        blocker = QSignalBlocker(self.combo_presets)
        self.combo_presets.setCurrentIndex(self.combo_presets.findData("custom"))
        del blocker
        self._settings = self._values()
        self._refresh_labels()
        # Apply during dragging, not only after it stops. Save less frequently.
        if not self._live_timer.isActive():
            self._live_timer.start(45)
        self._save_timer.start(300)

    def _select_preset(self, index):
        key = self.combo_presets.itemData(index)
        settings = self._values()
        if key in EQ_PRESETS:
            settings.update(enabled=True, bands=list(EQ_PRESETS[key]["bands"]), preamp=0)
        self._sync_controls(settings)
        self._flush()

    def _reset(self):
        settings = self._values()
        settings.update(preset="flat", bands=[0] * 10, preamp=0, auto_headroom=True)
        self._sync_controls(settings)
        self._flush()

    def _apply(self):
        if self._closed:
            return
        self._settings = self._values()
        self._error = ""
        if self.audio_player:
            self.audio_player.set_equalizer(self._settings, persist=False)
        self._refresh_labels()

    def _save(self):
        if not self._closed:
            update_config(equalizer=self._settings)

    def _flush(self, *args):
        if self._closed:
            return
        self._live_timer.stop()
        self._save_timer.stop()
        self._apply()
        self._save()

    def _on_error(self, message):
        if not self._closed:
            self._error = str(message)
            self._refresh_labels()

    def shutdown(self):
        if self._closed:
            return
        if self._live_timer.isActive():
            self._apply()
        if self._save_timer.isActive():
            self._save()
        self._live_timer.stop()
        self._save_timer.stop()
        self._closed = True
