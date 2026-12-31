import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path


def _resolve_config_dir() -> Path:
    custom = os.environ.get("SEVENTEENTHCAT_DATA_DIR")
    if custom:
        return Path(custom)
    target = Path.home() / ".seventeenth_cat"
    legacy = Path.home() / ".multistream_player"
    if not target.exists() and legacy.exists():
        try:
            legacy.rename(target)
        except OSError:
            staging = target.with_name(f"{target.name}.migrating")
            try:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                shutil.copytree(legacy, staging)
                staging.rename(target)
            except OSError:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
    return target


CONFIG_DIR = _resolve_config_dir()
CONFIG_FILE = CONFIG_DIR / "config.json"
_config_lock = threading.RLock()
_config_cache = None
_config_signature = None
_config_checked_at = 0.0

DEFAULT_CONFIG = {
    "yandex_token": "",
    "soundcloud_token": "",
    "proxy": "",
    "volume": 80,
    "repeat": False,
    "shuffle": False,
    "last_search": "",
    "font_family": "Ndot 55",
    "font_accent_only": True,
    "background_doodles": True,
    "accent_source": "stock",
    "accent_color": "#550000",
    "follow_wallpaper": True,
    "minimize_to_tray": True,
    "cat_animation_enabled": True,
    "wave_autocontinue": True,
    "preload_enabled": True,
    "use_rust_audio": True,
    "smtc_enabled": True,
    "sidebar_collapsed": False,
    "remote_enabled": False,
    "remote_port": 37282,
    "remote_token": "",
    "remote_pin": "",
    "start_minimized": False,
    "autostart_windows": False,
    "aggressive_bg_memory": True,
    "auto_check_updates": True,
    "skipped_update_version": "",
}

def load_config() -> dict:
    global _config_cache, _config_signature, _config_checked_at
    with _config_lock:
        now = time.monotonic()
        # Paint events can ask for theme data hundreds of times while the
        # window is resized. Saves update this cache synchronously; the
        # short stat interval still notices external edits promptly.
        if _config_cache is not None and now - _config_checked_at < 0.5:
            return _config_cache.copy()
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not CONFIG_FILE.exists():
            save_config(DEFAULT_CONFIG)
            return DEFAULT_CONFIG.copy()
        try:
            stat = CONFIG_FILE.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            _config_checked_at = now
            if _config_cache is not None and signature == _config_signature:
                return _config_cache.copy()
            with CONFIG_FILE.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return _config_cache.copy() if _config_cache is not None else DEFAULT_CONFIG.copy()
            _config_cache = {**DEFAULT_CONFIG, **data}
            _config_signature = signature
            return _config_cache.copy()
        except (OSError, ValueError):
            return _config_cache.copy() if _config_cache is not None else DEFAULT_CONFIG.copy()

def save_config(cfg: dict):
    global _config_cache, _config_signature, _config_checked_at
    with _config_lock:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=CONFIG_DIR,
                prefix="config.",
                suffix=".tmp",
                delete=False,
            ) as f:
                tmp_path = Path(f.name)
                json.dump(cfg, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, CONFIG_FILE)
            tmp_path = None
            stat = CONFIG_FILE.stat()
            _config_cache = {**DEFAULT_CONFIG, **cfg}
            _config_signature = (stat.st_mtime_ns, stat.st_size)
            _config_checked_at = time.monotonic()
        except Exception:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise


def update_config(**changes) -> dict:
    """Merge only changed settings, so a stale view cannot overwrite volume/auth."""
    with _config_lock:
        cfg = load_config()
        if CONFIG_FILE.exists() and _config_cache is None:
            # Transient read/parse failure with no cached state: do not clobber existing file.
            return {**cfg, **changes}
        cfg.update(changes)
        save_config(cfg)
        return cfg
