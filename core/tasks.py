"""Bounded background work with results delivered on Qt's GUI thread.

Workers are daemon threads: a stalled remote service cannot keep a closed player
alive. Cancelling a task ignores its result; it never forcibly terminates Python
or a QThread in the middle of a database/network operation.
"""

import itertools
import logging
import queue
import threading
from concurrent.futures import Future

from PyQt6.QtCore import QObject, Qt, pyqtSignal

logger = logging.getLogger(__name__)


class BackgroundExecutor:
    def __init__(self, max_workers=4, thread_name_prefix="background"):
        self._queue = queue.Queue()
        self._closed = False
        self._lock = threading.Lock()
        self._threads = []
        for index in range(max_workers):
            thread = threading.Thread(target=self._run, name=f"{thread_name_prefix}-{index}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def submit(self, function, *args, **kwargs):
        future = Future()
        with self._lock:
            if self._closed:
                future.cancel()
                return future
            self._queue.put((future, function, args, kwargs))
        return future

    def _run(self):
        while True:
            job = self._queue.get()
            if job is None:
                return
            future, function, args, kwargs = job
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(function(*args, **kwargs))
            except BaseException as error:
                future.set_exception(error)

    def shutdown(self, wait=False, cancel_futures=True):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if cancel_futures:
                while True:
                    try:
                        job = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if job is not None:
                        job[0].cancel()
            for _ in self._threads:
                self._queue.put(None)
        if wait:
            for thread in self._threads:
                thread.join()


class TaskRunner(QObject):
    _instance = None
    _completed = pyqtSignal(int, bool, object)

    @classmethod
    def get_instance(cls):
        if cls._instance is None or cls._instance._closed:
            cls._instance = cls()
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        # Separate lanes so a long wave/refill or a wallpaper palette scan can
        # never occupy the workers that serve typing, likes and auth.
        self._executors = {
            "interactive": BackgroundExecutor(max_workers=4, thread_name_prefix="ui-worker"),
            "wave": BackgroundExecutor(max_workers=2, thread_name_prefix="wave-worker"),
            "palette": BackgroundExecutor(max_workers=1, thread_name_prefix="palette-worker"),
        }
        self._ids = itertools.count(1)
        self._callbacks = {}
        self._futures = {}
        self._closed = False
        self._lock = threading.Lock()
        self._completed.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def submit(self, function, on_result=None, on_error=None, lane="interactive"):
        task_id = next(self._ids)

        def work():
            try:
                result, success = function(), True
            except Exception as error:
                result, success = error, False
            with self._lock:
                closed = self._closed
            if not closed:
                try:
                    self._completed.emit(task_id, success, result)
                except RuntimeError:
                    pass  # The owning Qt application has already been destroyed.

        with self._lock:
            if self._closed:
                return task_id
            self._callbacks[task_id] = (on_result, on_error)
            executor = self._executors.get(lane) or self._executors["interactive"]
            self._futures[task_id] = executor.submit(work)
        return task_id

    def cancel(self, task_id):
        with self._lock:
            self._callbacks.pop(task_id, None)
            future = self._futures.pop(task_id, None)
        if future:
            future.cancel()

    def _deliver(self, task_id, success, result):
        with self._lock:
            callbacks = self._callbacks.pop(task_id, None)
            self._futures.pop(task_id, None)
            closed = self._closed
        if closed or not callbacks:
            return
        callback = callbacks[0 if success else 1]
        if callback:
            callback(result)
        elif not success:
            logger.warning("Background task %s failed with no error handler",
                           task_id, exc_info=result if isinstance(result, BaseException) else None)

    def shutdown(self):
        with self._lock:
            self._closed = True
            self._callbacks.clear()
            self._futures.clear()
        for executor in self._executors.values():
            executor.shutdown()
