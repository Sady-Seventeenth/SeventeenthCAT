"""QR/device login with cancellable requests and timer-based OAuth polling."""

import io
import time
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import qrcode
from yandex_music import Client
from yandex_music.utils.request import Request
from PyQt6.QtCore import Qt, QObject, QUrl, QTimer, pyqtSignal
from PyQt6.QtGui import QPixmap, QDesktopServices, QFont
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame, QApplication

from core.config import update_config
from core.tasks import TaskRunner
from .components import PageHeader


class DeviceAuthWorker(QObject):
    code_ready = pyqtSignal(str, str, int)
    auth_success = pyqtSignal(str, str)
    auth_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = TaskRunner.get_instance()
        self._running = False
        self._generation = 0
        self._task = None
        self._client = None
        self._device_code = ""
        self._expires_at = 0.0
        self._interval = 5
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._poll)

    def start(self):
        self.stop()
        self._running = True
        generation = self._generation

        def request():
            client = Client(request=Request(timeout=(4, 8)))
            return client, client.request_device_code()

        self._task = self.runner.submit(
            request, lambda result, g=generation: self._on_requested(g, result),
            lambda error, g=generation: self._fail(g, "Не удалось получить код Яндекса. Проверь интернет и попробуй снова."))

    def isRunning(self):
        return self._running

    def _on_requested(self, generation, result):
        if generation != self._generation or not self._running:
            return
        self._task = None
        self._client, code = result
        if not code or not code.user_code or not code.device_code:
            self._fail(generation, "Яндекс не вернул одноразовый код. Попробуй ещё раз.")
            return
        self._device_code = code.device_code
        lifetime = int(code.expires_in or 300)
        self._expires_at = time.monotonic() + lifetime
        self._interval = max(1, int(code.interval or 5))
        self.code_ready.emit(code.user_code, code.verification_url or "https://ya.ru/device", lifetime)
        self.timer.start(self._interval * 1000)

    def _poll(self):
        if not self._running:
            return
        generation = self._generation
        if time.monotonic() >= self._expires_at:
            self._fail(generation, "Срок действия кода истёк. Получи новый код.")
            return
        client, code = self._client, self._device_code
        self._task = self.runner.submit(
            lambda: client.poll_device_token(code),
            lambda result, g=generation: self._on_polled(g, result),
            lambda error, g=generation: self._on_poll_error(g, error))

    def _on_polled(self, generation, result):
        if generation != self._generation or not self._running:
            return
        self._task = None
        token = getattr(result, "access_token", "")
        if token:
            self.stop()
            self.auth_success.emit(token, "")
        else:
            self.timer.start(self._interval * 1000)

    def _on_poll_error(self, generation, error):
        if generation != self._generation or not self._running:
            return
        self._task = None
        message = str(error).lower()  # Inspect OAuth codes, never display/log raw responses.
        if any(code in message for code in ("access_denied", "expired_token", "invalid_grant")):
            self._fail(generation, "Вход отклонён или код истёк. Попробуй снова.")
            return
        if "slow_down" in message:
            self._interval += 5
        self.timer.start(self._interval * 1000)

    def _fail(self, generation, message):
        if generation == self._generation and self._running:
            self.stop()
            self.auth_failed.emit(message)

    def stop(self):
        self._running = False
        self._generation += 1
        self.timer.stop()
        if self._task is not None:
            self.runner.cancel(self._task)
        self._task = None


class YandexLoginDialog(QDialog):
    login_successful = pyqtSignal(str, str)

    def __init__(self, ym_backend, parent=None, start_auth=True):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.runner = TaskRunner.get_instance()
        self._start_auth = start_auth
        self._started = False
        self._closed = False
        self._generation = 0
        self._task = None
        self._expires_at = 0.0
        self.raw_user_code = ""
        self.verification_url = "https://ya.ru/device"
        self.setWindowTitle("Вход в Яндекс Музыку")
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setMinimumSize(470, 560)
        self.resize(510, 610)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader("Войти по QR-коду", "Отсканируй код телефоном или открой страницу подтверждения в браузере."))
        self.qr_card = QFrame()
        self.qr_card.setObjectName("QrCard")
        self.qr_card.setFixedSize(226, 226)
        qr_layout = QVBoxLayout(self.qr_card)
        qr_layout.setContentsMargins(9, 9, 9, 9)
        self.qr_label = QLabel("Получаем код…")
        self.qr_label.setObjectName("QrLabel")
        self.qr_label.setWordWrap(True)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_layout.addWidget(self.qr_label)
        layout.addWidget(self.qr_card, alignment=Qt.AlignmentFlag.AlignCenter)
        code_row = QHBoxLayout()
        self.code_text = QLabel("Код ещё не получен")
        self.code_text.setObjectName("AuthCodeLabel")
        self.code_text.setTextFormat(Qt.TextFormat.PlainText)
        self.code_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = QFont("Consolas")
        font.setFamilies(["Consolas", "Segoe UI", "monospace"])
        font.setPixelSize(23)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 4.0)
        self.code_text.setFont(font)
        self.code_text.setStyleSheet("""
            #AuthCodeLabel {
                font-family: 'Consolas', 'Segoe UI', monospace;
                font-size: 23px;
                font-weight: 700;
                color: #f1f2ef;
            }
        """)
        code_row.addWidget(self.code_text, 1)
        self.btn_copy = QPushButton("Скопировать")
        self.btn_copy.setEnabled(False)
        self.btn_copy.clicked.connect(self._copy_code)
        code_row.addWidget(self.btn_copy)
        layout.addLayout(code_row)
        self.btn_browser = QPushButton("Открыть подтверждение в браузере")
        self.btn_browser.setObjectName("BrowserAuthBtn")
        self.btn_browser.setEnabled(False)
        self.btn_browser.clicked.connect(self._open_in_browser)
        layout.addWidget(self.btn_browser)
        self.status_lbl = QLabel("Получаем одноразовый код Яндекса…")
        self.status_lbl.setObjectName("MutedLabel")
        self.status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)
        layout.addStretch()
        actions = QHBoxLayout()
        self.btn_retry = QPushButton("Получить новый код")
        self.btn_retry.setEnabled(False)
        self.btn_retry.clicked.connect(self._retry)
        actions.addWidget(self.btn_retry)
        actions.addStretch()
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)
        actions.addWidget(self.btn_cancel)
        layout.addLayout(actions)
        self.worker = DeviceAuthWorker(self)
        self.worker.code_ready.connect(self._on_code_ready)
        self.worker.auth_success.connect(self._on_auth_success)
        self.worker.auth_failed.connect(self._on_auth_failed)
        self.countdown = QTimer(self)
        self.countdown.setInterval(1000)
        self.countdown.timeout.connect(self._update_countdown)
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.timeout.connect(lambda: self.btn_copy.setText("Скопировать"))

    def showEvent(self, event):
        super().showEvent(event)
        if self._start_auth and not self._started and not self._closed:
            self._started = True
            self.worker.start()

    def _retry(self):
        self._cancel_work()
        self.raw_user_code = ""
        self.qr_label.clear()
        self.qr_label.setText("Получаем код…")
        self.code_text.setText("Код ещё не получен")
        self.status_lbl.setText("Получаем новый одноразовый код…")
        self.btn_browser.setEnabled(False)
        self.btn_copy.setEnabled(False)
        self.btn_retry.setEnabled(False)
        self.worker.start()

    def _on_code_ready(self, user_code, verification_url, expires_in):
        if self._closed:
            return
        self.raw_user_code = user_code
        url = urlsplit(verification_url)
        self.verification_url = verification_url if url.scheme == "https" else "https://ya.ru/device"
        self.code_text.setText(" ".join(user_code[i:i + 4] for i in range(0, len(user_code), 4)).upper())
        self._render_qr(self._confirmation_url())
        self.btn_browser.setEnabled(True)
        self.btn_copy.setEnabled(True)
        self._expires_at = time.monotonic() + expires_in
        self._update_countdown()
        self.countdown.start()

    def _confirmation_url(self):
        url = urlsplit(self.verification_url)
        params = dict(parse_qsl(url.query, keep_blank_values=True))
        if self.raw_user_code:
            params["user_code"] = self.raw_user_code
        return urlunsplit((url.scheme, url.netloc, url.path, urlencode(params), url.fragment))

    def _render_qr(self, data):
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=4)
        qr.add_data(data)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        pixmap = QPixmap()
        pixmap.loadFromData(buffer.getvalue())
        self.qr_label.setPixmap(pixmap.scaled(208, 208, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.FastTransformation))

    def _update_countdown(self):
        remaining = max(0, int(self._expires_at - time.monotonic()))
        self.status_lbl.setText(f"Ожидаем подтверждение · осталось {remaining // 60}:{remaining % 60:02d}")
        if not remaining:
            self._on_auth_failed("Срок действия кода истёк. Получи новый код.")

    def _copy_code(self):
        if self.raw_user_code:
            QApplication.clipboard().setText(self.raw_user_code)
            self.btn_copy.setText("Скопировано")
            self.copy_timer.start(2000)

    def _open_in_browser(self):
        QDesktopServices.openUrl(QUrl(self._confirmation_url()))

    def _on_auth_success(self, token, username):
        if self._closed:
            return
        self.countdown.stop()
        self.status_lbl.setText("Подтверждение получено. Проверяем доступ к Музыке…")
        self.btn_browser.setEnabled(False)
        generation = self._generation
        self._task = self.runner.submit(
            lambda: self.ym_backend.prepare_client(token),
            lambda result, g=generation, t=token: self._on_client_prepared(g, t, result),
            lambda error, g=generation: self._on_prepare_error(g))

    def _on_client_prepared(self, generation, token, result):
        if self._closed or generation != self._generation:
            return
        self._task = None
        if not result[1]:
            self._on_auth_failed("Код подтверждён, но Яндекс Музыка не ответила. Предыдущий аккаунт не изменён.")
            return
        self.ym_backend.apply_client(token, result)
        update_config(yandex_token=token)
        self.login_successful.emit(token, self.ym_backend.account_login())
        self.accept()

    def _on_prepare_error(self, generation):
        if generation == self._generation and not self._closed:
            self._task = None
            self._on_auth_failed("Не удалось проверить аккаунт. Попробуй снова.")

    def _on_auth_failed(self, message):
        if not self._closed:
            self.worker.stop()
            self.countdown.stop()
            self.status_lbl.setText(message)
            self.btn_retry.setEnabled(True)
            self.btn_browser.setEnabled(False)

    def _cancel_work(self):
        self._generation += 1
        self.worker.stop()
        self.countdown.stop()
        self.copy_timer.stop()
        if self._task is not None:
            self.runner.cancel(self._task)
        self._task = None

    def hideEvent(self, event):
        self._cancel_work()
        super().hideEvent(event)

    def reject(self):
        self._cancel_work()
        super().reject()

    def closeEvent(self, event):
        self._cancel_work()
        super().closeEvent(event)

    def shutdown(self):
        self._closed = True
        self._cancel_work()
        self.reject()
