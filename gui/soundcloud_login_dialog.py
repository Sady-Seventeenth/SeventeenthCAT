"""SoundCloud browser-based login dialog with loopback token reception.

The dialog never announces success on its own: it hands the token to
``SettingsView`` and stays open in a "checking" state until the profile has
actually been verified against SoundCloud.  Browser-side failures (stale
bookmarklet, blocked cookie, mixed-content) are shown here verbatim.
"""

import logging

from PyQt6.QtCore import Qt, QUrl, pyqtSignal, QObject, QTimer
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QFrame,
    QScrollArea,
    QWidget,
    QApplication,
)

from core.fallback_backend import normalize_token
from core.sc_auth_server import SoundCloudAuthServer
from .components import PageHeader

logger = logging.getLogger(__name__)


class _AuthBridge(QObject):
    token_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str)


class SoundCloudLoginDialog(QDialog):
    """Dialog guiding user through SoundCloud browser login and waiting for the token."""

    token_received = pyqtSignal(str)

    VERIFY_TIMEOUT_MS = 30_000
    WAIT_TIMEOUT_MS = 180_000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SoundCloudLoginDialog")
        self.setWindowTitle("Вход в SoundCloud через браузер")
        self.setFixedWidth(520)
        self.setMinimumHeight(540)
        self.resize(520, 668)

        self._bridge = _AuthBridge(self)
        self._bridge.token_signal.connect(self._on_token_received)
        self._bridge.error_signal.connect(self._on_server_error)
        self.server = SoundCloudAuthServer(
            port=37281,
            on_token=self._bridge.token_signal.emit,
            on_error=self._bridge.error_signal.emit,
        )
        self._received_token = None
        self._verifying = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        header = PageHeader(
            "Вход в SoundCloud",
            "Перенос сессии из твоего браузера (Chrome, Edge, Firefox)",
        )
        layout.addWidget(header)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_content = QWidget()
        body_layout = QVBoxLayout(scroll_content)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)

        # Step 1: Open soundcloud.com
        step1_box = QFrame()
        step1_box.setObjectName("SettingsCard")
        step1_layout = QVBoxLayout(step1_box)
        step1_layout.setContentsMargins(14, 12, 14, 12)
        step1_layout.setSpacing(8)

        lbl_step1 = QLabel("1. Открой SoundCloud в браузере и выполни вход:")
        lbl_step1.setObjectName("SectionTitle")
        step1_layout.addWidget(lbl_step1)

        self.btn_open_sc = QPushButton("Открыть soundcloud.com в браузере")
        self.btn_open_sc.clicked.connect(self._open_soundcloud)
        step1_layout.addWidget(self.btn_open_sc)
        body_layout.addWidget(step1_box)

        # Step 2: Transfer token
        step2_box = QFrame()
        step2_box.setObjectName("SettingsCard")
        step2_layout = QVBoxLayout(step2_box)
        step2_layout.setContentsMargins(14, 12, 14, 12)
        step2_layout.setSpacing(8)

        lbl_step2 = QLabel("2. Перенеси токен в плеер (выбери любой способ):")
        lbl_step2.setObjectName("SectionTitle")
        step2_layout.addWidget(lbl_step2)

        self.btn_open_helper = QPushButton("Открыть страницу входа и закладку")
        self.btn_open_helper.setProperty("class", "accent-btn")
        self.btn_open_helper.setToolTip(
            "Рекомендуемый способ: открывает страницу с закладкой на текущий запуск плеера"
        )
        self.btn_open_helper.clicked.connect(self._open_helper_page)
        step2_layout.addWidget(self.btn_open_helper)

        alt_row = QHBoxLayout()
        alt_row.setSpacing(8)
        self.btn_copy_bm = QPushButton("Скопировать закладку")
        self.btn_copy_bm.setToolTip(
            "Копирует javascript-адрес закладки. Вставь его как URL новой закладки."
        )
        self.btn_copy_bm.clicked.connect(self._copy_bookmarklet)
        alt_row.addWidget(self.btn_copy_bm, 1)

        self.btn_copy_snippet = QPushButton("Команда для консоли (F12)")
        self.btn_copy_snippet.setToolTip(
            "На странице soundcloud.com нажми F12 → Console → вставь и нажми Enter"
        )
        self.btn_copy_snippet.clicked.connect(self._copy_snippet)
        alt_row.addWidget(self.btn_copy_snippet, 1)
        step2_layout.addLayout(alt_row)

        body_layout.addWidget(step2_box)

        # Manual fallback: works even when the browser blocks loopback/insecure
        # requests or the cookie is HttpOnly.
        manual_box = QFrame()
        manual_box.setObjectName("SettingsCard")
        manual_layout = QVBoxLayout(manual_box)
        manual_layout.setContentsMargins(14, 12, 14, 12)
        manual_layout.setSpacing(8)
        manual_label = QLabel(
            "Браузер блокирует передачу? Вставь значение cookie oauth_token "
            "(DevTools → Application → Cookies → soundcloud.com):"
        )
        manual_label.setObjectName("MutedLabel")
        manual_label.setWordWrap(True)
        manual_layout.addWidget(manual_label)
        manual_row = QHBoxLayout()
        self.input_manual_token = QLineEdit()
        self.input_manual_token.setPlaceholderText("Значение oauth_token")
        self.input_manual_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_manual_token.returnPressed.connect(self._submit_manual_token)
        manual_row.addWidget(self.input_manual_token, 1)
        self.btn_manual_login = QPushButton("Войти по токену")
        self.btn_manual_login.clicked.connect(self._submit_manual_token)
        manual_row.addWidget(self.btn_manual_login)
        manual_layout.addLayout(manual_row)
        body_layout.addWidget(manual_box)

        # Status indicator
        self.status_box = QFrame()
        self.status_box.setObjectName("SettingsCard")
        status_layout = QVBoxLayout(self.status_box)
        status_layout.setContentsMargins(14, 12, 14, 12)
        self.status_lbl = QLabel("⏳ Запуск локального слушателя…")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setWordWrap(True)
        status_layout.addWidget(self.status_lbl)
        body_layout.addWidget(self.status_box)

        body_layout.addStretch()
        scroll_area.setWidget(scroll_content)
        layout.addWidget(scroll_area, 1)

        actions = QHBoxLayout()
        actions.addStretch()
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)
        actions.addWidget(self.btn_cancel)
        layout.addLayout(actions)

        # Timers
        self._bm_timer = QTimer(self)
        self._bm_timer.setSingleShot(True)
        self._bm_timer.timeout.connect(
            lambda: self.btn_copy_bm.setText("Скопировать закладку")
        )

        self._snippet_timer = QTimer(self)
        self._snippet_timer.setSingleShot(True)
        self._snippet_timer.timeout.connect(
            lambda: self.btn_copy_snippet.setText("Команда для консоли (F12)")
        )

        self._wait_timer = QTimer(self)
        self._wait_timer.setSingleShot(True)
        self._wait_timer.timeout.connect(self._on_wait_timeout)

        self._verify_timer = QTimer(self)
        self._verify_timer.setSingleShot(True)
        self._verify_timer.timeout.connect(self._on_verify_timeout)

        self._close_timer = QTimer(self)
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(self.accept)

    # --- server lifecycle -------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        if not self.server.is_running and not self._verifying:
            self._start_server()

    def _start_server(self):
        try:
            port = self.server.start()
        except Exception as exc:
            logger.exception("Не удалось запустить SoundCloudAuthServer")
            self._set_status(f"✗ Ошибка запуска локального сервера: {exc}", "#ef4444")
            return
        self._set_status(
            f"⏳ Ожидаем токен из браузера (порт {port}). "
            "Если браузер не передаёт токен, вставь его вручную ниже.",
            None,
        )
        self._wait_timer.start(self.WAIT_TIMEOUT_MS)

    def _set_status(self, text, color=None):
        self.status_lbl.setText(text)
        if color:
            self.status_lbl.setStyleSheet(f"color: {color}; font-weight: bold;")
        else:
            self.status_lbl.setStyleSheet("")

    def _set_inputs_enabled(self, enabled):
        for widget in (
            self.btn_open_sc, self.btn_open_helper, self.btn_copy_bm,
            self.btn_copy_snippet, self.btn_manual_login,
            self.input_manual_token,
        ):
            widget.setEnabled(enabled)
        self.btn_cancel.setEnabled(True)

    # --- browser actions --------------------------------------------------
    def _open_soundcloud(self):
        QDesktopServices.openUrl(QUrl("https://soundcloud.com"))

    def _open_helper_page(self):
        if not self.server.is_running:
            self._start_server()
        port = self.server.bound_port or self.server.requested_port
        QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{port}/auth"))

    def _copy_bookmarklet(self):
        if not self.server.is_running and not self._verifying:
            self._start_server()
        bm = self.server.get_bookmarklet_code()
        QApplication.clipboard().setText(bm)
        self.btn_copy_bm.setText("✓ Закладка скопирована в буфер!")
        self._bm_timer.start(2500)

    def _copy_snippet(self):
        if not self.server.is_running and not self._verifying:
            self._start_server()
        snippet = self.server.get_console_snippet()
        QApplication.clipboard().setText(snippet)
        self.btn_copy_snippet.setText("✓ Команда скопирована в буфер!")
        self._snippet_timer.start(2500)

    def _submit_manual_token(self):
        token = normalize_token(self.input_manual_token.text())
        if not token:
            self._set_status("Введи значение cookie oauth_token.", "#ef4444")
            self.input_manual_token.setFocus()
            return
        self._on_token_received(token)

    # --- token / verification --------------------------------------------
    def _on_token_received(self, token: str):
        token = normalize_token(token)
        if not token:
            self._set_status("Пустой токен. Скопируй значение oauth_token ещё раз.", "#ef4444")
            return
        if self._verifying and token == self._received_token:
            return
        self._received_token = token
        self._verifying = True
        self._wait_timer.stop()
        self._verify_timer.start(self.VERIFY_TIMEOUT_MS)
        self.server.stop()
        self._set_status("⏳ Токен получен. Проверяем аккаунт SoundCloud…", None)
        self._set_inputs_enabled(False)
        self.token_received.emit(token)

    def set_verification_result(self, success: bool, message: str = "", username: str = ""):
        """Called by the host after the real profile request finishes."""
        self._verify_timer.stop()
        self._verifying = False
        if success:
            name = username or "SoundCloud"
            self._set_status(f"✓ Вход выполнен: {name}", "#22c55e")
            self._set_inputs_enabled(False)
            self.btn_cancel.setEnabled(False)
            self._close_timer.start(900)
            return
        reason = (message or "SoundCloud не подтвердил токен.").strip()
        self._set_status(f"✗ Не удалось войти: {reason}", "#ef4444")
        self._received_token = None
        self._set_inputs_enabled(True)
        if not self.server.is_running:
            try:
                self.server.start()
            except Exception:
                logger.warning("Could not restart SoundCloudAuthServer after failed verification", exc_info=True)
        self._wait_timer.start(self.WAIT_TIMEOUT_MS)

    def _on_verify_timeout(self):
        if not self._verifying:
            return
        self._verifying = False
        self._received_token = None
        self._set_status(
            "✗ Проверка не завершилась за 30 секунд. Проверь интернет и прокси, "
            "затем повтори вход.",
            "#ef4444",
        )
        self._set_inputs_enabled(True)
        if not self.server.is_running:
            try:
                self.server.start()
            except Exception:
                logger.warning("Could not restart SoundCloudAuthServer after verify timeout", exc_info=True)
        self._wait_timer.start(self.WAIT_TIMEOUT_MS)

    def _on_server_error(self, message: str):
        if self._verifying:
            return
        logger.warning("SoundCloud login dialog: %s", message)
        self._set_status(
            f"✗ Браузер не смог передать токен: {message}\n"
            "Нажми «Открыть страницу входа» и повтори.",
            "#ef4444",
        )
        self._set_inputs_enabled(True)

    def _on_wait_timeout(self):
        if self._verifying or self._received_token:
            return
        self._set_status(
            "⏳ Токен так и не пришёл. Открой страницу входа заново или вставь "
            "oauth_token вручную.",
            "#f59e0b",
        )

    # --- shutdown ---------------------------------------------------------
    def closeEvent(self, event):
        self._bm_timer.stop()
        self._snippet_timer.stop()
        self._wait_timer.stop()
        self._verify_timer.stop()
        self._close_timer.stop()
        self.server.stop()
        super().closeEvent(event)

    def reject(self):
        self._bm_timer.stop()
        self._snippet_timer.stop()
        self._wait_timer.stop()
        self._verify_timer.stop()
        self._close_timer.stop()
        self.server.stop()
        super().reject()
