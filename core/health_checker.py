"""Non-blocking, cancellable service monitoring without long-lived QThreads."""

import logging
import socket
import time

import requests
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from .tasks import TaskRunner

logger = logging.getLogger(__name__)


class HealthChecker(QObject):
    health_updated = pyqtSignal(dict)
    network_status_changed = pyqtSignal(bool)
    connectivity_restored = pyqtSignal()

    def __init__(self, proxy="", fallback_backend=None, parent=None):
        super().__init__(parent)
        self.proxy = proxy
        self.fallback_backend = fallback_backend
        self.is_online = True
        self._running = False
        self._task = None
        self._generation = 0
        self.runner = TaskRunner.get_instance()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._check_async)

    def start(self):
        if not self._running:
            self._running = True
            self.timer.start(0)

    def isRunning(self):
        return self._running

    def request_check(self):
        """Always measure after this click, never publish an older in-flight check."""
        self._running = True
        self.timer.stop()
        self._generation += 1
        if self._task is not None:
            self.runner.cancel(self._task)
            self._task = None
        self._check_async()

    def set_proxy(self, proxy):
        if proxy != self.proxy:
            self.proxy = proxy
            self._generation += 1
            if self._task is not None:
                self.runner.cancel(self._task)
                self._task = None
            if self._running:
                self.timer.start(0)

    def stop(self):
        self._running = False
        self._generation += 1
        self.timer.stop()
        if self._task is not None:
            self.runner.cancel(self._task)
        self._task = None

    def _check_async(self):
        if not self._running or self._task is not None:
            return
        generation, proxy = self._generation, self.proxy

        def check():
            report = self.check_all(proxy)
            online = any(service.get("ok") for service in report.values()) or self.is_internet_available(timeout=1.5)
            return report, online

        self._task = self.runner.submit(
            check, lambda result, g=generation: self._on_checked(g, result),
            lambda error, g=generation: self._on_check_failed(g))

    def _on_checked(self, generation, result):
        if generation != self._generation or not self._running:
            return
        self._task = None
        report, online = result
        if online != self.is_online:
            was_offline = not self.is_online
            self.is_online = online
            self.network_status_changed.emit(online)
            if was_offline and online:
                self.connectivity_restored.emit()
        self.health_updated.emit(report)
        self.timer.start(15000)

    def _on_check_failed(self, generation):
        if generation == self._generation and self._running:
            self._task = None
            self.health_updated.emit({source: {"ok": False, "ping": 0, "msg": "Не удалось измерить пинг. Попробуй ещё раз."}
                                      for source in ("yandex", "soundcloud")})
            self.timer.start(15000)

    def is_internet_available(self, timeout=2.5):
        for host in ("1.1.1.1", "77.88.8.8"):
            try:
                with socket.create_connection((host, 53), timeout=timeout):
                    return True
            except OSError:
                logger.debug("Ignored exception in %s", "is_internet_available", exc_info=True)
        proxies = {"http": self.proxy, "https": self.proxy} if getattr(self, "proxy", "") else None
        try:
            response = requests.get("https://api.music.yandex.net/ping", proxies=proxies, timeout=timeout)
            return response.status_code in (200, 404)
        except requests.RequestException:
            return False

    def check_all(self, proxy=None):
        proxy = self.proxy if proxy is None else proxy
        proxies = {"http": proxy, "https": proxy} if proxy else None
        if self.fallback_backend:
            cid = self.fallback_backend.get_active_client_id()
        else:
            from .fallback_backend import FallbackBackend
            cid = FallbackBackend().get_active_client_id()
        report = {}
        for source, url, options in (
            ("yandex", "https://api.music.yandex.net/ping", {"proxies": proxies, "headers": {"Cache-Control": "no-cache"}}),
            ("soundcloud", "https://api-v2.soundcloud.com/search/tracks", {
                "params": {"q": "test", "limit": 1, "client_id": cid}, "proxies": proxies,
                "headers": {"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"}}),
        ):
            start = time.monotonic()
            try:
                response = requests.get(url, timeout=(3, 4), **options)
                ping = round((time.monotonic() - start) * 1000)
                ok = response.status_code == 200 or (source == "yandex" and response.status_code == 404)
                if ok:
                    message = f"Онлайн ({ping} мс)"
                elif source == "soundcloud" and response.status_code in (401, 403):
                    message = "SoundCloud отклонил ключ API; поиск попробует обновить его."
                else:
                    message = f"Сервер ответил HTTP {response.status_code}"
            except requests.RequestException:
                ping, ok = 0, False
                message = "Нет ответа; проверь подключение" if source == "yandex" else "Нет ответа; проверь VPN или прокси"
            report[source] = {"ok": ok, "ping": ping, "msg": message, "checked_at": time.time()}
        return report

    shutdown = stop
