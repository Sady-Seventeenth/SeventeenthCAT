"""Rotating file logging for the player.

``run.bat`` starts ``pythonw.exe``, which has no console, so every diagnostic
must go to a file.  SoundCloud OAuth tokens are secrets: callers log only a
fingerprint, and the formatter redacts token-like fragments as a second line of
defence.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

LOG_DIR_NAME = "logs"
LOG_FILE_NAME = "app.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# ``token=...``, ``oauth_token: ...``, ``Authorization: ...`` inside a message.
_KV_SECRET = re.compile(
    r"(?iu)\b(oauth[_-]?token|access[_-]?token|refresh[_-]?token|authorization|nonce|token|datadome|dd)"
    r"(\s*[=:]\s*)([^\s&,;\"'<>]+)"
)
# ``OAuth <token>`` / ``Bearer <token>`` headers echoed by a library.
_SCHEME_SECRET = re.compile(r"(?iu)\b(OAuth|Bearer)\s+[A-Za-z0-9._~+/=-]{8,}")


def redact(text: str) -> str:
    """Mask token-like values in an arbitrary log line."""
    text = str(text)
    text = _SCHEME_SECRET.sub(lambda m: f"{m.group(1)} ***", text)
    text = _KV_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    return text


def token_fingerprint(token: str) -> str:
    """Stable, non-reversible identifier used instead of a token in logs."""
    token = (token or "").strip()
    if not token:
        return "-"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:10]


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def _log_directory(log_dir: Optional[Path] = None) -> Path:
    if log_dir is not None:
        return Path(log_dir)
    # Imported lazily so SEVENTEENTHCAT_DATA_DIR can override the data folder
    # before the config module is imported.
    from .config import CONFIG_DIR

    return Path(CONFIG_DIR) / LOG_DIR_NAME


def setup_logging(debug: Optional[bool] = None, log_dir: Optional[Path] = None) -> Path:
    """Attach a rotating file handler to the root logger and return the path."""
    directory = _log_directory(log_dir)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / LOG_FILE_NAME
    except OSError:
        import tempfile

        directory = Path(tempfile.gettempdir()) / "SeventeenthCAT-logs"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / LOG_FILE_NAME

    if debug is None:
        debug = os.environ.get("SEVENTEENTHCAT_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")

    root = logging.getLogger()
    for handler in root.handlers:
        if getattr(handler, "_seventeenthcat_file", False):
            return path

    root.setLevel(logging.DEBUG if debug else logging.INFO)
    formatter = RedactingFormatter(_LOG_FORMAT)

    file_handler = RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler._seventeenthcat_file = True  # type: ignore[attr-defined]
    root.addHandler(file_handler)

    # A real terminal (source run from cmd) still gets live output.
    stderr = sys.stderr
    if stderr is not None and getattr(stderr, "isatty", lambda: False)():
        stream = logging.StreamHandler(stderr)
        stream.setFormatter(formatter)
        root.addHandler(stream)

    logging.getLogger("urllib3").setLevel(logging.DEBUG if debug else logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.INFO if debug else logging.WARNING)
    logging.getLogger("yt_dlp").setLevel(logging.DEBUG if debug else logging.WARNING)

    def _excepthook(exc_type, exc, tb):
        logging.getLogger("unhandled").critical(
            "Необработанное исключение", exc_info=(exc_type, exc, tb)
        )
        if sys.stderr is not None:
            sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _excepthook
    return path
