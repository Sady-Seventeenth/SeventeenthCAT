"""Dialog for configuring and pairing the SeventeenthCAT mobile remote control."""

from __future__ import annotations

import io
from typing import Optional

import qrcode
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class RemoteDialog(QDialog):
    """Pairing dialog displaying QR code, LAN URL, 4-digit PIN, and client count."""

    enabled_toggled = pyqtSignal(bool)
    credentials_regenerated = pyqtSignal(str, str)

    def __init__(self, server, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.server = server
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(self._reset_copy_button)

        self.setWindowTitle("Пульт с телефона")
        self.setMinimumSize(420, 620)
        self.resize(440, 640)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel("Пульт с телефона")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        self.enable_checkbox = QCheckBox("Включить веб-пульт в локальной сети")
        self.enable_checkbox.setChecked(bool(getattr(server, "is_running", False)))
        self.enable_checkbox.toggled.connect(self._on_enabled_toggled)
        layout.addWidget(self.enable_checkbox)

        # QR Card
        qr_card = QFrame()
        qr_card.setObjectName("QrCard")
        qr_card.setFixedSize(240, 240)
        qr_layout = QVBoxLayout(qr_card)
        qr_layout.setContentsMargins(12, 12, 12, 12)
        qr_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.qr_label = QLabel()
        self.qr_label.setObjectName("QrLabel")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setFixedSize(216, 216)
        qr_layout.addWidget(self.qr_label)

        qr_row = QHBoxLayout()
        qr_row.addStretch(1)
        qr_row.addWidget(qr_card)
        qr_row.addStretch(1)
        layout.addLayout(qr_row)

        # URL row
        url_label_caption = QLabel("Ссылка для входа")
        url_label_caption.setObjectName("MutedLabel")
        layout.addWidget(url_label_caption)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_label = QLabel("")
        self.url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.url_label.setWordWrap(True)
        url_row.addWidget(self.url_label, 1)

        self.btn_copy = QPushButton("Копировать ссылку")
        self.btn_copy.clicked.connect(self._copy_url)
        url_row.addWidget(self.btn_copy)
        layout.addLayout(url_row)

        # PIN row
        pin_card = QFrame()
        pin_card.setObjectName("SettingsCard")
        pin_layout = QHBoxLayout(pin_card)
        pin_layout.setContentsMargins(16, 12, 16, 12)

        pin_caption = QLabel("PIN-код")
        pin_caption.setObjectName("MutedLabel")
        pin_layout.addWidget(pin_caption)
        pin_layout.addStretch(1)

        self.pin_label = QLabel("0000")
        self.pin_label.setObjectName("AuthCodeLabel")
        self.pin_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pin_layout.addWidget(self.pin_label)
        layout.addWidget(pin_card)

        # Clients count & actions
        status_row = QHBoxLayout()
        self.clients_label = QLabel("Подключено устройств: 0")
        self.clients_label.setObjectName("MutedLabel")
        status_row.addWidget(self.clients_label)
        status_row.addStretch(1)
        layout.addLayout(status_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        self.btn_regenerate = QPushButton("Обновить токен / PIN")
        self.btn_regenerate.clicked.connect(self._on_regenerate)
        btn_row.addWidget(self.btn_regenerate)
        btn_row.addStretch(1)

        self.btn_close = QPushButton("Закрыть")
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

        # Russian Wi-Fi hint
        hint = QLabel(
            "Телефон и компьютер должны быть в одной Wi-Fi сети — отсканируй QR-код камерой или введи PIN-код"
        )
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._connected_clients_signal = False
        if hasattr(self.server, "clients_changed"):
            self.server.clients_changed.connect(self._update_clients_count)
            self._connected_clients_signal = True

        self.sync_from_server()

    def sync_from_server(self) -> None:
        """Refresh URL, PIN, QR code, checkbox, and active client count from server."""
        running = bool(getattr(self.server, "is_running", False))
        self.enable_checkbox.blockSignals(True)
        self.enable_checkbox.setChecked(running)
        self.enable_checkbox.blockSignals(False)

        access_url = self.server.get_access_url()
        qr_url = self.server.get_qr_url()
        pin = self.server.get_pin()

        self.url_label.setText(access_url)
        self.pin_label.setText(pin)
        self._render_qr(qr_url)
        self._update_clients_count(self.server.client_count())

    def _render_qr(self, data: str) -> None:
        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=6,
            border=3,
        )
        qr.add_data(data)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        pixmap = QPixmap()
        pixmap.loadFromData(buffer.getvalue())
        self.qr_label.setPixmap(
            pixmap.scaled(
                208,
                208,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
        )

    def _on_enabled_toggled(self, checked: bool) -> None:
        self.enabled_toggled.emit(bool(checked))
        self.sync_from_server()

    def _on_regenerate(self) -> None:
        new_token, new_pin = self.server.regenerate_credentials()
        self.sync_from_server()
        self.credentials_regenerated.emit(new_token, new_pin)

    def _copy_url(self) -> None:
        url = self.url_label.text().strip()
        if not url:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(url)
        self.btn_copy.setText("Скопировано")
        self._copy_timer.start(2000)

    def _reset_copy_button(self) -> None:
        self.btn_copy.setText("Копировать ссылку")

    def _update_clients_count(self, count: int) -> None:
        self.clients_label.setText(f"Подключено устройств: {int(count)}")

    def closeEvent(self, event) -> None:
        self._disconnect_server()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._disconnect_server()
        super().done(result)

    def _disconnect_server(self) -> None:
        self._copy_timer.stop()
        if self._connected_clients_signal:
            self._connected_clients_signal = False
            try:
                self.server.clients_changed.disconnect(self._update_clients_count)
            except (TypeError, RuntimeError):
                pass
