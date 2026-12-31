from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QCheckBox, QPushButton, QLineEdit

from core.wave import (
    MOODS, DIVERSITIES, LANGUAGES, BUILTIN_PRESETS, active_preset,
    normalize_preset, get_presets, save_active_preset, save_preset, delete_preset,
)
from .components import PageHeader, icon_button, WheelSafeComboBox, WheelSafeSlider
from .icons import render_trash_icon


class WavePresetsDialog(QDialog):
    preset_applied = pyqtSignal(dict, bool)

    def __init__(self, parent=None, ym_backend=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.setWindowTitle("Пресеты моей волны")
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setMinimumWidth(450)
        self.resize(520, 570)
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)
        layout.addWidget(PageHeader("Настроить мою волну", "Твой вкус, нужное настроение и немного новых открытий."))

        presets_row = QHBoxLayout()
        self.combo_presets = WheelSafeComboBox()
        self.combo_presets.setAccessibleName("Сохранённые пресеты")
        presets_row.addWidget(self.combo_presets, 1)
        self.btn_delete = icon_button(render_trash_icon(), "Удалить свой пресет", 34)
        self.btn_delete.clicked.connect(self._delete_selected)
        presets_row.addWidget(self.btn_delete)
        layout.addLayout(presets_row)

        form = QFormLayout()
        form.setSpacing(12)
        self.combo_mood = self._combo(MOODS, "Настроение")
        self.combo_diversity = self._combo(DIVERSITIES, "Характер музыки")
        self.combo_language = self._combo(LANGUAGES, "Язык музыки")
        form.addRow("Настроение", self.combo_mood)
        form.addRow("Музыка", self.combo_diversity)
        form.addRow("Язык", self.combo_language)

        # Source balance controls
        balance_container = QVBoxLayout()
        balance_container.setSpacing(4)
        self.slider_balance = WheelSafeSlider(Qt.Orientation.Horizontal)
        self.slider_balance.setRange(0, 100)
        self.slider_balance.setSingleStep(5)
        self.slider_balance.setPageStep(25)
        self.slider_balance.setValue(50)
        self.slider_balance.setAccessibleName("Баланс источников")
        slider_row = QHBoxLayout()
        slider_row.setSpacing(8)
        lbl_ym = QLabel("ЯМ")
        lbl_ym.setObjectName("MutedLabel")
        lbl_sc = QLabel("СК")
        lbl_sc.setObjectName("MutedLabel")
        slider_row.addWidget(lbl_ym)
        slider_row.addWidget(self.slider_balance, 1)
        slider_row.addWidget(lbl_sc)
        self.lbl_balance = QLabel("50% Яндекс / 50% SoundCloud")
        self.lbl_balance.setObjectName("BalanceLabel")
        balance_container.addLayout(slider_row)
        balance_container.addWidget(self.lbl_balance)
        form.addRow("Источники", balance_container)

        layout.addLayout(form)
        self.chk_seed_likes = QCheckBox("Отталкиваться от моих любимых треков")
        self.chk_seed_likes.setToolTip("Волна начнётся с радио по одному из твоих лайков. Без лайков используется персональная станция Яндекса.")
        layout.addWidget(self.chk_seed_likes)

        save_row = QHBoxLayout()
        self.input_name = QLineEdit()
        self.input_name.setPlaceholderText("Название своего пресета")
        self.input_name.setMaxLength(80)
        self.input_name.setAccessibleName("Название нового пресета")
        save_row.addWidget(self.input_name, 1)
        self.btn_save = QPushButton("Сохранить набор")
        self.btn_save.clicked.connect(self._save_named)
        save_row.addWidget(self.btn_save)
        layout.addLayout(save_row)
        self.status_label = QLabel("Настройки применятся к новой волне, а текущий трек не прервётся.")
        self.status_label.setObjectName("MutedLabel")
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status_label)
        layout.addStretch()

        actions = QHBoxLayout()
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)
        actions.addWidget(self.btn_cancel)
        actions.addStretch()
        self.btn_apply = QPushButton("Применить")
        self.btn_apply.clicked.connect(lambda: self._apply(False))
        actions.addWidget(self.btn_apply)
        self.btn_listen = QPushButton("Применить и слушать")
        self.btn_listen.setProperty("class", "accent-btn")
        self.btn_listen.clicked.connect(lambda: self._apply(True))
        actions.addWidget(self.btn_listen)
        layout.addLayout(actions)

        self._reload_presets(active_preset().get("name", ""))
        self._set_values(active_preset())
        self.combo_presets.currentIndexChanged.connect(self._select_preset)
        for combo in (self.combo_mood, self.combo_diversity, self.combo_language):
            combo.currentIndexChanged.connect(self._mark_custom)
        self.chk_seed_likes.toggled.connect(self._mark_custom)
        self.slider_balance.valueChanged.connect(self._on_slider_changed)

    def _is_ym_authorized(self):
        return bool(self.ym_backend and getattr(self.ym_backend, "is_authorized", False) and getattr(self.ym_backend, "client", None))

    def _update_balance_label(self, val):
        if not self._is_ym_authorized():
            self.lbl_balance.setText("100% SoundCloud (Яндекс не авторизован)")
            return
        if val == 0:
            self.lbl_balance.setText("100% Яндекс Музыка")
        elif val == 50:
            self.lbl_balance.setText("Сбалансированно (50% Яндекс / 50% SoundCloud)")
        elif val == 100:
            self.lbl_balance.setText("100% SoundCloud")
        elif val < 50:
            self.lbl_balance.setText(f"Больше Яндекса ({100 - val}% Яндекс / {val}% SoundCloud)")
        else:
            self.lbl_balance.setText(f"Больше SoundCloud ({val}% SoundCloud / {100 - val}% Яндекс)")

    def _check_auth_lock(self):
        if not self._is_ym_authorized():
            self.slider_balance.setValue(100)
            self.slider_balance.setEnabled(False)
            tooltip = "Для включения треков из Яндекс Музыки войдите в аккаунт Яндекса."
            self.slider_balance.setToolTip(tooltip)
            self.lbl_balance.setToolTip(tooltip)
            self.lbl_balance.setText("100% SoundCloud (Яндекс не авторизован)")
        else:
            self.slider_balance.setEnabled(True)
            self.slider_balance.setToolTip("Передвиньте ползунок для настройки соотношения источников")
            self.lbl_balance.setToolTip("")

    def _on_slider_changed(self, val):
        self._update_balance_label(val)
        self._mark_custom()

    @staticmethod
    def _combo(options, name):
        combo = WheelSafeComboBox()
        combo.setAccessibleName(name)
        for label, value in options:
            combo.addItem(label, value)
        return combo

    def values(self):
        return normalize_preset({
            "mood": self.combo_mood.currentData(),
            "diversity": self.combo_diversity.currentData(),
            "language": self.combo_language.currentData(),
            "seed_likes": self.chk_seed_likes.isChecked(),
            "source_balance": self.slider_balance.value() if self._is_ym_authorized() else 100,
        })

    def _reload_presets(self, selected_name=""):
        self._loading = True
        self.combo_presets.clear()
        self.combo_presets.addItem("Свой вариант", None)
        for preset in get_presets():
            self.combo_presets.addItem(preset["name"], preset)
            if preset["name"] == selected_name:
                self.combo_presets.setCurrentIndex(self.combo_presets.count() - 1)
        self._loading = False
        self._update_delete()

    def _set_values(self, preset):
        preset = normalize_preset(preset)
        self._loading = True
        for key, combo in (("mood", self.combo_mood), ("diversity", self.combo_diversity), ("language", self.combo_language)):
            combo.setCurrentIndex(combo.findData(preset[key]))
        self.chk_seed_likes.setChecked(preset["seed_likes"])
        self.slider_balance.setValue(preset.get("source_balance", 50))
        self._check_auth_lock()
        self._update_balance_label(self.slider_balance.value())
        self._loading = False

    def _select_preset(self, index):
        if self._loading:
            return
        preset = self.combo_presets.itemData(index)
        if preset:
            self._set_values(preset)
            self.input_name.setText(preset["name"] if preset["name"] not in {p["name"] for p in BUILTIN_PRESETS} else "")
        self._update_delete()

    def _mark_custom(self, *args):
        if not self._loading:
            self.combo_presets.setCurrentIndex(0)
            self._update_delete()

    def _update_delete(self):
        selected = self.combo_presets.currentData() or {}
        builtin = {p["name"] for p in BUILTIN_PRESETS}
        self.btn_delete.setEnabled(bool(selected.get("name") and selected["name"] not in builtin))

    def _save_named(self):
        name = self.input_name.text().strip()
        if not name:
            self.status_label.setText("Введи название набора, чтобы сохранить его.")
            self.input_name.setFocus()
            return
        try:
            save_preset(name, self.values())
        except ValueError as error:
            self.status_label.setText(str(error))
            return
        self._reload_presets(name)
        self.status_label.setText(f"Пресет «{name}» сохранён и будет доступен после перезапуска.")

    def _delete_selected(self):
        selected = self.combo_presets.currentData()
        if self.btn_delete.isEnabled() and selected:
            delete_preset(selected["name"])
            self._reload_presets()
            self.input_name.clear()
            self.status_label.setText("Свой пресет удалён. Текущие параметры остались на месте.")

    def _apply(self, listen):
        preset = self.values()
        selected = self.combo_presets.currentData()
        if selected and all(preset[key] == normalize_preset(selected)[key] for key in preset):
            preset["name"] = selected["name"]
        save_active_preset(preset)
        self.preset_applied.emit(preset, listen)
        self.accept()
