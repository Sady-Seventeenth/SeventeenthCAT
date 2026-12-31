"""Local HTTP/SSE server for mobile PWA remote control of SeventeenthCAT.

Provides a calm, dark, responsive single-page mobile web app (Now Playing,
Queue, Search & Wave, Artist & Album drill-down) over the local network with
QR-token and 4-digit PIN auth. Uses only Python stdlib plus already-installed
PyQt6.
"""

from __future__ import annotations

import base64
import copy
import hmac
import html
import http.cookies
import http.server
import json
import logging
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger(__name__)

DEFAULT_REMOTE_PORT = 37282
COOKIE_NAME = "sc_remote_token"
MAX_REQUEST_BODY_BYTES = 64 * 1024
MAX_PIN_ATTEMPTS = 5
PIN_LOCKOUT_SECONDS = 30.0
SSE_WAIT_INTERVAL = 0.25
SSE_KEEPALIVE_SECONDS = 15.0
CACHE_TTL_SECONDS = 300.0
MAX_SEARCH_CACHE_ITEMS = 120

ALLOWED_COMMANDS = frozenset({
    "play_pause",
    "next",
    "prev",
    "seek",
    "volume",
    "toggle_like",
    "toggle_shuffle",
    "toggle_repeat",
    "play_queue_index",
    "remove_queue_index",
    "clear_upcoming",
    "start_wave",
    "play_playlist",
    "play_search_result",
    "play_artist",
    "play_artist_track",
    "play_album_track",
})

# Minimal 1x1 dark PNG fallback when assets/icon.png is unavailable.
_FALLBACK_ICON_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def detect_local_ip() -> str:
    """Detect the preferred LAN IPv4 address without sending network traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()

    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip and not hostname_ip.startswith("127."):
            return hostname_ip
    except OSError:
        pass

    return "127.0.0.1"


def _resolve_icon_path() -> Optional[Path]:
    """Locate assets/icon.png both from source tree and PyInstaller bundle."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "icon.png")
    candidates.append(Path(__file__).resolve().parent.parent / "assets" / "icon.png")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _generate_pin() -> str:
    """Generate a cryptographically random 4-digit PIN string."""
    return f"{secrets.randbelow(10000):04d}"


def _generate_token() -> str:
    """Generate a URL-safe random session token."""
    return secrets.token_urlsafe(16)


def _normalize_hex(value: Any, default: str) -> str:
    """Validate #RRGGBB hex color string, falling back to default."""
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 7 and text.startswith("#"):
            hex_part = text[1:]
            if all(ch in "0123456789abcdefABCDEF" for ch in hex_part):
                return text
    return default


def _normalize_accent(value: Any) -> str:
    return _normalize_hex(value, "#550000")


def _source_bucket(item: dict[str, Any]) -> str:
    raw = str(item.get("source") or item.get("platform") or "").strip().lower()
    if raw in ("soundcloud", "sc", "fb", "fallback"):
        return "soundcloud"
    return "yandex"


def _split_search_results(raw: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Normalize search callback output into (yandex, soundcloud, combined)."""
    yandex: list[dict[str, Any]] = []
    soundcloud: list[dict[str, Any]] = []

    if isinstance(raw, dict):
        ym_in = raw.get("yandex") or raw.get("ym") or []
        sc_in = raw.get("soundcloud") or raw.get("sc") or []
        if not isinstance(ym_in, list):
            ym_in = list(ym_in)
        if not isinstance(sc_in, list):
            sc_in = list(sc_in)
        for item in ym_in:
            if isinstance(item, dict):
                entry = copy.deepcopy(item)
                entry.setdefault("source", "yandex")
                yandex.append(entry)
        for item in sc_in:
            if isinstance(item, dict):
                entry = copy.deepcopy(item)
                entry.setdefault("source", "soundcloud")
                soundcloud.append(entry)
    else:
        seq = list(raw) if raw else []
        for item in seq:
            if not isinstance(item, dict):
                continue
            entry = copy.deepcopy(item)
            if _source_bucket(entry) == "soundcloud":
                soundcloud.append(entry)
            else:
                yandex.append(entry)

    # Cap total while preserving order in each bucket.
    half = MAX_SEARCH_CACHE_ITEMS // 2
    yandex = yandex[:half]
    soundcloud = soundcloud[:half]

    combined: list[dict[str, Any]] = []
    for idx, entry in enumerate(yandex):
        raw_id = entry.get("id")
        entry.setdefault("_cache_id", str(raw_id) if raw_id not in (None, "") else f"ym_{idx}")
        combined.append(entry)
    for idx, entry in enumerate(soundcloud):
        raw_id = entry.get("id")
        entry.setdefault("_cache_id", str(raw_id) if raw_id not in (None, "") else f"sc_{idx}")
        combined.append(entry)

    return yandex, soundcloud, combined


_MANIFEST_JSON = json.dumps(
    {
        "name": "SeventeenthCAT Remote",
        "short_name": "17CAT",
        "description": "Мобильный пульт управления SeventeenthCAT",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0d0f0f",
        "theme_color": "#0d0f0f",
        "icons": [
            {
                "src": "/icon.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            }
        ],
    },
    ensure_ascii=False,
).encode("utf-8")


def _build_pin_page(accent: str = "#550000", message: str = "") -> bytes:
    """Build compact dark PIN entry page HTML."""
    safe_accent = _normalize_accent(accent)
    error_html = (
        f'<div class="error" id="err">{html.escape(message)}</div>'
        if message
        else '<div class="error" id="err"></div>'
    )
    page = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0d0f0f">
<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/icon.png">
<title>SeventeenthCAT — Вход</title>
<style>
:root {{
  --bg: #0d0f0f;
  --surface: #141718;
  --card: #1b1f21;
  --line: rgba(241, 242, 239, 0.08);
  --text: #f1f2ef;
  --muted: #8f9b9e;
  --accent: {safe_accent};
  --accent-fg: #d94b5d;
}}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{
  background: var(--bg);
  color: var(--text);
  min-height: 100vh;
  min-height: 100dvh;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}}
.card {{
  width: 100%;
  max-width: 340px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 28px 24px;
  text-align: center;
}}
.logo {{
  width: 52px;
  height: 52px;
  border-radius: 12px;
  margin-bottom: 16px;
  border: 1px solid var(--line);
}}
.cat-line {{
  width: 96px;
  height: 12px;
  margin: 0 auto 12px;
  display: block;
  color: var(--accent-fg);
}}
h1 {{ font-size: 20px; font-weight: 700; margin-bottom: 8px; letter-spacing: -0.01em; }}
p {{ font-size: 13px; color: var(--muted); margin-bottom: 20px; line-height: 1.45; }}
input {{
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 12px;
  color: var(--text);
  font-size: 28px;
  letter-spacing: 12px;
  text-align: center;
  padding: 12px 12px 12px 24px;
  margin-bottom: 12px;
  outline: none;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-variant-numeric: tabular-nums;
}}
input:focus {{ border-color: var(--accent-fg); }}
button {{
  width: 100%;
  height: 44px;
  background: var(--accent);
  color: #fff;
  border: 1px solid var(--line);
  border-radius: 12px;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}}
button:disabled {{ opacity: 0.5; }}
.error {{ color: #f08a94; font-size: 13px; min-height: 20px; margin-top: 12px; }}
</style>
</head>
<body>
<div class="card">
  <img class="logo" src="/icon.png" alt="SeventeenthCAT">
  <h1>SeventeenthCAT</h1>
  <svg class="cat-line" viewBox="0 0 96 12" fill="none" aria-hidden="true">
    <path d="M2 8H36L40 2L44 8H52L56 2L60 8H94" stroke="currentColor" stroke-width="1.5" stroke-linecap="square" stroke-linejoin="miter"/>
  </svg>
  <p>Введите 4-значный PIN-код из окна пульта</p>
  <form id="pinForm" autocomplete="off">
    <input id="pinInput" type="tel" inputmode="numeric" maxlength="4" pattern="[0-9]{{4}}" placeholder="0000" autofocus required>
    <button id="submitBtn" type="submit">Подключиться</button>
  </form>
  {error_html}
</div>
<script>
const form = document.getElementById('pinForm');
const input = document.getElementById('pinInput');
const btn = document.getElementById('submitBtn');
const err = document.getElementById('err');
form.addEventListener('submit', async (e) => {{
  e.preventDefault();
  const pin = input.value.replace(/\\D/g, '').slice(0, 4);
  if (pin.length !== 4) {{
    err.textContent = 'Введите 4 цифры';
    return;
  }}
  btn.disabled = true;
  err.textContent = '';
  try {{
    const res = await fetch('/api/auth', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{pin}})
    }});
    if (res.ok) {{
      window.location.replace('/');
      return;
    }}
    const data = await res.json().catch(() => ({{}}));
    if (res.status === 429) {{
      err.textContent = data.error || 'Слишком много попыток. Подождите 30 секунд';
    }} else {{
      err.textContent = data.error || 'Неверный PIN-код';
    }}
    input.value = '';
    input.focus();
  }} catch (_) {{
    err.textContent = 'Нет связи с компьютером';
  }} finally {{
    btn.disabled = false;
  }}
}});
</script>
</body>
</html>"""
    return page.encode("utf-8")


_APP_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#0d0f0f">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/icon.png">
<link rel="apple-touch-icon" href="/icon.png">
<title>SeventeenthCAT</title>
<style>
:root {
  --bg: #0d0f0f;
  --surface: #141718;
  --card: #1b1f21;
  --line: rgba(241, 242, 239, 0.08);
  --line-strong: rgba(241, 242, 239, 0.14);
  --text: #f1f2ef;
  --muted: #8b9699;
  --accent: #550000;
  --accent-fg: #d94b5d;
}
* { box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }
html, body { height: 100%; background: var(--bg); color: var(--text); }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
svg { display: block; flex-shrink: 0; }

/* Header */
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: max(12px, env(safe-area-inset-top)) 16px 8px;
  background: var(--bg);
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  font-weight: 700;
  font-size: 14px;
  letter-spacing: -0.01em;
}
.brand img {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid var(--line);
}
.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #525c5f;
}
.status-dot.online { background: #34c77b; }
.status-dot.offline { background: #d94b5d; }
.header-divider {
  width: 100%;
  height: 10px;
  padding: 0 16px;
  background: var(--bg);
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.header-divider svg { width: 120px; height: 10px; color: var(--accent-fg); opacity: 0.7; }

main {
  flex: 1;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 16px 16px 24px;
}
.view-panel { display: none; }
.view-panel.active { display: block; }

/* Shared buttons */
.btn-reset {
  background: transparent;
  border: none;
  color: inherit;
  cursor: pointer;
  font: inherit;
}
.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 0;
  padding: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--text);
  border-radius: 50%;
  width: 44px;
  height: 44px;
  cursor: pointer;
}
.icon-btn:active { background: var(--card); }
.play-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 0;
  padding: 0;
  width: 64px;
  height: 64px;
  border-radius: 50%;
  background: var(--accent);
  border: 1px solid var(--line-strong);
  color: #fff;
  cursor: pointer;
}
.play-btn:active { opacity: 0.88; }
.play-btn svg.play-ico { transform: translateX(1px); }

.sub-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 0;
  padding: 0;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: transparent;
  border: 1px solid transparent;
  color: var(--muted);
  cursor: pointer;
}
.sub-btn.active {
  color: var(--accent-fg);
  background: var(--surface);
  border-color: var(--line);
}
.sub-btn.active::after {
  content: "";
  position: absolute;
  bottom: 5px;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent-fg);
}

.btn-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 36px;
  padding: 0 14px;
  border-radius: 8px;
  background: var(--card);
  border: 1px solid var(--line);
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.btn-pill.primary {
  background: var(--accent);
  border-color: var(--line-strong);
  color: #fff;
}
.btn-pill:active { opacity: 0.85; }

/* Now Playing */
.np-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 20px;
  padding-top: 4px;
}
.cover-box {
  width: min(78vw, 312px);
  aspect-ratio: 1;
  border-radius: 16px;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: center;
}
.cover-box img { width: 100%; height: 100%; object-fit: cover; display: block; }
.cover-ph { color: var(--muted); opacity: 0.55; }
.track-meta { width: 100%; text-align: center; padding: 0 8px; }
.track-title {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.015em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.track-artist {
  display: inline-block;
  max-width: 100%;
  font-size: 14px;
  color: var(--muted);
  margin-top: 4px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  background: transparent;
  border: none;
  padding: 2px 4px;
  font-family: inherit;
}
.track-artist.link { color: var(--muted); cursor: pointer; }
.track-artist.link:active { color: var(--accent-fg); }

.seek-wrap { width: 100%; }
.time-row {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: var(--muted);
  margin-top: 8px;
  font-variant-numeric: tabular-nums;
}
input[type=range] {
  -webkit-appearance: none;
  appearance: none;
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: var(--card);
  outline: none;
}
input[type=range]::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--text);
  border: 2px solid var(--accent-fg);
  cursor: pointer;
}
.controls-main {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 24px;
  width: 100%;
}
.controls-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  max-width: 240px;
}
.vol-wrap {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--muted);
}
.vol-val {
  width: 36px;
  text-align: right;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

/* Section headers & lists */
.section-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
  gap: 12px;
}
.section-bar h2 { font-size: 17px; font-weight: 700; letter-spacing: -0.01em; }
.sub-heading {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  margin: 16px 0 8px;
}
.list { display: flex; flex-direction: column; gap: 8px; }
.item {
  display: flex;
  align-items: center;
  gap: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 8px 10px;
  min-height: 60px;
}
.item.current { border-color: var(--accent-fg); background: var(--card); }
.thumb {
  width: 44px;
  height: 44px;
  border-radius: 8px;
  overflow: hidden;
  flex-shrink: 0;
  background: var(--card);
  border: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
}
.thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.item-main { flex: 1; min-width: 0; cursor: pointer; }
.item-title {
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.item-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
  margin-top: 2px;
  min-width: 0;
}
.artist-link {
  background: transparent;
  border: none;
  padding: 0;
  font: inherit;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: pointer;
  text-align: left;
  max-width: 100%;
}
.artist-link:active { color: var(--accent-fg); }
.item-dur {
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.item-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  line-height: 0;
  padding: 0;
  width: 34px;
  height: 34px;
  border-radius: 8px;
  background: transparent;
  border: 1px solid var(--line);
  color: var(--muted);
  cursor: pointer;
  flex-shrink: 0;
}
.item-del:active { color: var(--accent-fg); border-color: var(--accent-fg); }

/* Search & segmented control */
.wave-btn {
  width: 100%;
  height: 44px;
  border-radius: 12px;
  background: var(--accent);
  border: 1px solid var(--line-strong);
  color: #fff;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-bottom: 12px;
}
.search-box {
  position: relative;
  margin-bottom: 12px;
}
.search-box svg {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  pointer-events: none;
}
.search-input {
  width: 100%;
  height: 44px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  color: var(--text);
  padding: 0 12px 0 38px;
  font-size: 14px;
  outline: none;
}
.search-input:focus { border-color: var(--accent-fg); }

.segmented {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 4px;
  margin-bottom: 12px;
}
.seg-btn {
  height: 36px;
  border-radius: 8px;
  background: transparent;
  border: none;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  padding: 0 8px;
  font-variant-numeric: tabular-nums;
}
.seg-btn.active {
  background: var(--card);
  color: var(--text);
  border: 1px solid var(--line);
}

/* Artist & Album views */
.back-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
}
.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 12px 0 8px;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.artist-hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
  padding: 4px 0 16px;
}
.artist-avatar {
  width: 96px;
  height: 96px;
  border-radius: 50%;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
}
.artist-avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
.artist-name { font-size: 22px; font-weight: 700; letter-spacing: -0.015em; }
.artist-genres { font-size: 12px; color: var(--muted); }
.artist-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-top: 4px;
}
.carousel {
  display: flex;
  gap: 10px;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  padding-bottom: 6px;
  margin-bottom: 12px;
}
.carousel::-webkit-scrollbar { display: none; }
.album-card {
  width: 116px;
  flex-shrink: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 8px;
  cursor: pointer;
  text-align: left;
  color: var(--text);
}
.album-cover {
  width: 100%;
  aspect-ratio: 1;
  border-radius: 8px;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
  margin-bottom: 8px;
}
.album-cover img { width: 100%; height: 100%; object-fit: cover; display: block; }
.album-title {
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.album-year {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
  font-variant-numeric: tabular-nums;
}
.album-header {
  display: flex;
  gap: 14px;
  align-items: center;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px;
  margin-bottom: 14px;
}
.album-header .album-cover { width: 72px; height: 72px; margin-bottom: 0; flex-shrink: 0; }
.album-meta { min-width: 0; flex: 1; }
.album-meta-title {
  font-size: 16px;
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.album-meta-sub { font-size: 12px; color: var(--muted); margin: 4px 0 8px; }

.empty {
  text-align: center;
  color: var(--muted);
  font-size: 13px;
  padding: 24px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
}

/* Bottom Navigation */
nav {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  border-top: 1px solid var(--line);
  background: var(--surface);
  padding-bottom: env(safe-area-inset-bottom);
}
nav button {
  position: relative;
  background: transparent;
  border: none;
  color: var(--muted);
  height: 58px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
}
nav button.active { color: var(--text); }
nav button.active::before {
  content: "";
  position: absolute;
  top: 0;
  left: 24px;
  right: 24px;
  height: 2px;
  border-radius: 0 0 2px 2px;
  background: var(--accent-fg);
}
.src-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 700;
  color: var(--muted);
  background: rgba(255,255,255,0.08);
  vertical-align: middle;
}
.vol-mute-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.vol-mute-btn:active { background: rgba(255,255,255,0.08); }
.search-clear {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.btn-pill.danger {
  background: #b91c1c;
  color: #fff;
  border-color: #ef4444;
}
.queue-note {
  font-size: 11px;
  color: var(--muted);
  text-align: center;
  padding: 6px 0 2px;
}
.toast {
  position: fixed;
  left: 50%;
  bottom: 76px;
  transform: translateX(-50%);
  max-width: calc(100vw - 32px);
  padding: 8px 14px;
  border-radius: 10px;
  background: rgba(28, 30, 34, 0.96);
  border: 1px solid rgba(255,255,255,0.12);
  color: #f1f2ef;
  font-size: 12px;
  z-index: 90;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.18s ease;
}
.toast.show { opacity: 1; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <img src="/icon.png" alt="">
    <span>SeventeenthCAT</span>
  </div>
  <div class="status-dot" id="statusDot" title="Статус подключения"></div>
</header>
<div class="header-divider" aria-hidden="true">
  <svg viewBox="0 0 120 10" fill="none">
    <path d="M0 8H48L52 2L56 8H64L68 2L72 8H120" stroke="currentColor" stroke-width="1.5" stroke-linecap="square" stroke-linejoin="miter"/>
  </svg>
</div>

<main id="mainScroll">
  <!-- Tab 1: Now Playing -->
  <section class="view-panel active" id="tab-now">
    <div class="np-wrap">
      <div class="cover-box">
        <img id="npCover" alt="" style="display:none">
        <div class="cover-ph" id="npPlaceholder">
          <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
        </div>
      </div>
      <div class="track-meta">
        <div class="track-title" id="npTitle">Ничего не играет</div>
        <div>
          <button class="track-artist" id="npArtist" type="button">Выберите трек или включите волну</button>
          <span class="src-badge" id="npSource" style="display:none"></span>
        </div>
      </div>
      <div class="seek-wrap">
        <input id="seekRange" type="range" min="0" max="100" value="0" step="1">
        <div class="time-row">
          <span id="curTime">0:00</span>
          <span id="durTime">0:00</span>
        </div>
      </div>
      <div class="controls-main">
        <button class="icon-btn" id="btnPrev" aria-label="Предыдущий">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="19 20 9 12 19 4 19 20" fill="currentColor" stroke="none"/><line x1="5" y1="19" x2="5" y2="5"/></svg>
        </button>
        <button class="play-btn" id="btnPlay" aria-label="Воспроизведение">
          <svg class="play-ico" width="24" height="24" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>
        </button>
        <button class="icon-btn" id="btnNext" aria-label="Следующий">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 4 15 12 5 20 5 4" fill="currentColor" stroke="none"/><line x1="19" y1="5" x2="19" y2="19"/></svg>
        </button>
      </div>
      <div class="controls-sub">
        <button class="sub-btn" id="btnShuffle" aria-label="Перемешать">
          <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="4" y1="4" x2="9" y2="9"/></svg>
        </button>
        <button class="sub-btn" id="btnLike" aria-label="Нравится">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>
        </button>
        <button class="sub-btn" id="btnRepeat" aria-label="Повтор">
          <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>
        </button>
      </div>
      <div class="vol-wrap">
        <button class="vol-mute-btn" id="btnMute" type="button" aria-label="Без звука">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
        </button>
        <input id="volRange" type="range" min="0" max="100" value="70" step="1">
        <span class="vol-val" id="volVal">70%</span>
      </div>
    </div>
  </section>

  <!-- Tab 2: Queue -->
  <section class="view-panel" id="tab-queue">
    <div class="section-bar">
      <h2>Очередь</h2>
      <button class="btn-pill" id="btnClearQueue">Очистить далее</button>
    </div>
    <div class="list" id="queueList">
      <div class="empty">Очередь пуста</div>
    </div>
  </section>

  <!-- Tab 3: Search & Wave -->
  <section class="view-panel" id="tab-search">
    <button class="wave-btn" id="btnWave">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12h3l3-7 4 14 3-7h7"/></svg>
      <span>Моя волна</span>
    </button>
    <div class="search-box">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
      <input class="search-input" id="searchInput" type="search" placeholder="Поиск в Яндекс Музыке и SoundCloud">
      <button class="search-clear" id="btnSearchClear" type="button" aria-label="Очистить" style="display:none">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    </div>
    <div id="searchResultsWrap" style="display:none">
      <div class="segmented">
        <button class="seg-btn active" id="searchSegYm" data-src="yandex">Яндекс Музыка · 0</button>
        <button class="seg-btn" id="searchSegSc" data-src="soundcloud">SoundCloud · 0</button>
      </div>
      <div class="list" id="searchResults"></div>
    </div>
    <div class="sub-heading">Плейлисты</div>
    <div class="list" id="playlistList">
      <div class="empty">Загрузка плейлистов</div>
    </div>
  </section>

  <!-- Artist View -->
  <section class="view-panel" id="view-artist">
    <div class="back-bar">
      <button class="back-btn" id="btnArtistBack" type="button">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        <span>Назад</span>
      </button>
    </div>
    <div id="artistContent">
      <div class="empty">Загрузка исполнителя</div>
    </div>
  </section>

  <!-- Album View -->
  <section class="view-panel" id="view-album">
    <div class="back-bar">
      <button class="back-btn" id="btnAlbumBack" type="button">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        <span>Назад</span>
      </button>
    </div>
    <div id="albumContent">
      <div class="empty">Загрузка альбома</div>
    </div>
  </section>
</main>

<div class="toast" id="toast" role="status" aria-live="polite"></div>

<nav>
  <button class="active" data-tab="now">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
    <span>Сейчас</span>
  </button>
  <button data-tab="queue">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>
    <span>Очередь</span>
  </button>
  <button data-tab="search">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
    <span>Поиск</span>
  </button>
</nav>

<script>
const $ = (id) => document.getElementById(id);

const SVG_PLAY = '<svg class="play-ico" width="24" height="24" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
const SVG_PAUSE = '<svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>';
const SVG_HEART_OFF = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>';
const SVG_HEART_ON = '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>';
const SVG_NOTE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
const SVG_CLOSE = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
const SVG_USER = '<svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>';
const SVG_PLAY_SM = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="transform:translateX(1px)"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
const SVG_SHUFFLE_SM = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="4" y1="4" x2="9" y2="9"/></svg>';

let state = {};
let seeking = false;
let volDragging = false;
let lastCoverUrl = '';
let searchTimer = null;
let searchData = { yandex: [], soundcloud: [] };
let searchTab = 'yandex';
let activeTab = 'now';
let prevPanelBeforeArtist = 'tab-now';
let currentArtist = null;
let artistTab = 'yandex';
let currentAlbum = null;
let currentAlbumTracks = [];
let es = null;
let reconnectTimer = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function fmtTime(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m + ':' + String(s).padStart(2, '0');
}

function fmtDur(item) {
  const sec = Number(item.duration_sec ?? item.duration ?? 0);
  return sec > 0 ? fmtTime(sec) : '';
}

window._thumbFallback = function(img) {
  const p = img && img.parentElement;
  if (p) p.innerHTML = SVG_NOTE;
};

window._avatarFallback = function(img) {
  const p = img && img.parentElement;
  if (p) p.innerHTML = SVG_USER;
};

function thumbHtml(coverUrl) {
  if (!coverUrl) return `<div class="thumb">${SVG_NOTE}</div>`;
  const src = '/api/cover?url=' + encodeURIComponent(coverUrl);
  return `<div class="thumb"><img src="${esc(src)}" alt="" loading="lazy" onerror="_thumbFallback(this)"></div>`;
}

function setStatus(ok) {
  $('statusDot').className = 'status-dot ' + (ok ? 'online' : 'offline');
}

let toastTimer = null;
let lastNonZeroVol = 70;
let playlistsLoadedAt = 0;
let clearQueueConfirmTimer = null;

function showToast(msg) {
  const el = $('toast');
  if (!el) return;
  el.textContent = String(msg || '');
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2400);
}

async function sendCmd(action, payload = {}) {
  try {
    const res = await fetch('/api/command', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action, payload})
    });
    if (res.status === 401) { window.location.reload(); return; }
    if (res.status === 410) {
      setStatus(false);
      showToast('Список устарел, обновляем…');
      setTimeout(() => setStatus(true), 2200);
      if (activeTab === 'search' && typeof doSearch === 'function' && $('searchInput').value.trim()) {
        doSearch();
      }
      return;
    }
    if (!res.ok) {
      showToast('Не удалось выполнить команду');
    }
  } catch (_) {
    showToast('Нет связи с плеером');
  }
}

function applyAccent(accent, accentFg) {
  if (typeof accent === 'string' && /^#[0-9a-fA-F]{6}$/.test(accent)) {
    document.documentElement.style.setProperty('--accent', accent);
  }
  if (typeof accentFg === 'string' && /^#[0-9a-fA-F]{6}$/.test(accentFg)) {
    document.documentElement.style.setProperty('--accent-fg', accentFg);
  }
}

function showPanel(panelId) {
  document.querySelectorAll('.view-panel').forEach((p) => p.classList.toggle('active', p.id === panelId));
  $('mainScroll').scrollTop = 0;
}

function selectNavTab(tab) {
  activeTab = tab;
  document.querySelectorAll('nav button').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  showPanel('tab-' + tab);
  if (tab === 'search' && (Date.now() - playlistsLoadedAt > 60000)) {
    playlistsLoadedAt = Date.now();
    loadPlaylists();
  }
}

function renderState(s) {
  state = s || {};
  applyAccent(state.accent_1 || '#550000', state.accent_fg || '#d94b5d');

  const track = state.current_track || state.track || null;
  const title = state.title ?? (track && track.title) ?? 'Ничего не играет';
  const artist = state.artist ?? (track && track.artist) ?? '';
  const coverUrl = state.cover_url ?? (track && track.cover_url) ?? '';
  const isPlaying = Boolean(state.is_playing);
  const pos = Number(state.position ?? state.position_sec ?? 0);
  const dur = Number(state.duration ?? state.duration_sec ?? 0);
  const vol = Math.round(Number(state.volume ?? 70));
  const liked = Boolean(state.is_liked ?? state.liked);
  const shuffle = Boolean(state.shuffle);
  const repeat = Boolean(state.repeat && state.repeat !== 'off' && state.repeat !== 0);

  $('npTitle').textContent = title || 'Ничего не играет';
  const npArtist = $('npArtist');
  if (artist) {
    npArtist.textContent = artist;
    npArtist.classList.add('link');
    npArtist.dataset.artist = artist;
    npArtist.dataset.source = String((track && track.source) || state.source || '');
    npArtist.dataset.ymId = String((track && track.ym_artist_id) || '');
    npArtist.dataset.scId = String((track && track.sc_artist_id) || '');
  } else {
    npArtist.textContent = track ? '' : 'Выберите трек или включите волну';
    npArtist.classList.remove('link');
    npArtist.dataset.artist = '';
  }

  const npSrc = $('npSource');
  if (npSrc) {
    const rawSrc = String((track && track.source) || state.source || '').toLowerCase();
    const label = rawSrc === 'yandex' ? 'ЯМ' : (rawSrc === 'soundcloud' ? 'СК' : (rawSrc === 'local' ? 'ФАЙЛ' : ''));
    npSrc.textContent = label;
    npSrc.style.display = label ? 'inline-block' : 'none';
  }

  $('btnPlay').innerHTML = isPlaying ? SVG_PAUSE : SVG_PLAY;

  if (coverUrl !== lastCoverUrl) {
    lastCoverUrl = coverUrl;
    const img = $('npCover');
    const ph = $('npPlaceholder');
    if (coverUrl) {
      img.onload = () => { img.style.display = 'block'; ph.style.display = 'none'; };
      img.onerror = () => { img.style.display = 'none'; ph.style.display = 'flex'; };
      img.src = '/api/cover?url=' + encodeURIComponent(coverUrl);
    } else {
      img.style.display = 'none';
      ph.style.display = 'flex';
    }
  }

  if (!seeking) {
    $('seekRange').max = dur > 0 ? Math.floor(dur) : 100;
    $('seekRange').value = dur > 0 ? Math.min(Math.floor(pos), Math.floor(dur)) : 0;
    $('curTime').textContent = fmtTime(pos);
    $('durTime').textContent = fmtTime(dur);
  }
  if (!volDragging) {
    const clampedVol = Math.max(0, Math.min(100, vol));
    if (clampedVol > 0) lastNonZeroVol = clampedVol;
    $('volRange').value = clampedVol;
    $('volVal').textContent = clampedVol + '%';
  }

  $('btnLike').classList.toggle('active', liked);
  $('btnLike').innerHTML = liked ? SVG_HEART_ON : SVG_HEART_OFF;
  $('btnShuffle').classList.toggle('active', shuffle);
  $('btnRepeat').classList.toggle('active', repeat);

  renderQueue(
    Array.isArray(state.queue) ? state.queue : [],
    Number(state.queue_index ?? -1),
    Number(state.queue_offset ?? 0),
    Number(state.queue_total ?? (Array.isArray(state.queue) ? state.queue.length : 0)),
  );
}

function renderQueue(queue, curIdx, offset = 0, total = 0) {
  const el = $('queueList');
  if (!queue.length) {
    el.innerHTML = '<div class="empty">Очередь пуста</div>';
    return;
  }
  const note = total > queue.length
    ? `<div class="queue-note">Показано ${offset + 1}–${offset + queue.length} из ${total}</div>`
    : '';
  el.innerHTML = note + queue.map((item, idx) => {
    const realIdx = offset + idx;
    const t = esc(item.title || 'Без названия');
    const a = esc(item.artist || '');
    const src = esc(item.source || '');
    const dur = fmtDur(item);
    const cls = realIdx === curIdx ? 'item current' : 'item';
    return `<div class="${cls}">
      ${thumbHtml(item.cover_url)}
      <div class="item-main" data-qidx="${realIdx}">
        <div class="item-title">${t}</div>
        <div class="item-sub">
          <button class="artist-link" type="button" data-open-artist="${a}" data-artist-src="${src}" data-ym-id="${esc(item.ym_artist_id || '')}" data-sc-id="${esc(item.sc_user_id || '')}">${a}</button>
        </div>
      </div>
      ${dur ? `<span class="item-dur">${dur}</span>` : ''}
      <button class="item-del" data-ridx="${realIdx}" aria-label="Удалить">${SVG_CLOSE}</button>
    </div>`;
  }).join('');
}

function renderSearchTracks() {
  const ym = searchData.yandex || [];
  const sc = searchData.soundcloud || [];
  $('searchSegYm').textContent = `Яндекс Музыка · ${ym.length}`;
  $('searchSegSc').textContent = `SoundCloud · ${sc.length}`;
  $('searchSegYm').classList.toggle('active', searchTab === 'yandex');
  $('searchSegSc').classList.toggle('active', searchTab === 'soundcloud');

  const items = searchTab === 'soundcloud' ? sc : ym;
  const el = $('searchResults');
  if (!items.length) {
    el.innerHTML = '<div class="empty">В этом источнике ничего не найдено</div>';
    return;
  }
  el.innerHTML = items.map((t, i) => {
    const title = esc(t.title || 'Без названия');
    const artist = esc(t.artist || '');
    const src = esc(t.source || searchTab);
    const sid = esc(t.id ?? t._cache_id ?? i);
    const dur = fmtDur(t);
    return `<div class="item">
      ${thumbHtml(t.cover_url)}
      <div class="item-main" data-sid="${sid}" data-sidx="${i}" data-ssrc="${esc(searchTab)}">
        <div class="item-title">${title}</div>
        <div class="item-sub">
          <button class="artist-link" type="button" data-open-artist="${artist}" data-artist-src="${src}" data-ym-id="${esc(t.ym_artist_id || '')}" data-sc-id="${esc(t.sc_user_id || '')}">${artist}</button>
        </div>
      </div>
      ${dur ? `<span class="item-dur">${dur}</span>` : ''}
    </div>`;
  }).join('');
}

async function loadPlaylists() {
  try {
    const res = await fetch('/api/playlists');
    if (res.status === 401) { window.location.reload(); return; }
    const data = await res.json();
    const list = Array.isArray(data) ? data : (data.playlists || []);
    const el = $('playlistList');
    if (!list.length) {
      el.innerHTML = '<div class="empty">Плейлистов пока нет</div>';
      return;
    }
    el.innerHTML = list.map((p) => {
      const id = esc(p.id ?? '');
      const title = esc(p.title || 'Плейлист');
      const cnt = Number(p.track_count ?? 0);
      return `<div class="item">
        ${thumbHtml(p.cover_url || '')}
        <div class="item-main" data-pid="${id}">
          <div class="item-title">${title}</div>
          <div class="item-sub">${cnt} треков</div>
        </div>
      </div>`;
    }).join('');
  } catch (_) {
    $('playlistList').innerHTML = '<div class="empty">Не удалось загрузить плейлисты</div>';
  }
}

async function doSearch(q) {
  const wrap = $('searchResultsWrap');
  const el = $('searchResults');
  if (!q.trim()) {
    wrap.style.display = 'none';
    el.innerHTML = '';
    return;
  }
  wrap.style.display = 'block';
  el.innerHTML = '<div class="empty">Поиск</div>';
  try {
    const res = await fetch('/api/search?q=' + encodeURIComponent(q.trim()));
    if (res.status === 401) { window.location.reload(); return; }
    const data = await res.json();
    if (Array.isArray(data)) {
      const ym = [];
      const sc = [];
      data.forEach((item) => {
        const s = String(item.source || '').toLowerCase();
        if (s === 'soundcloud' || s === 'sc' || s === 'fb') sc.push(item);
        else ym.push(item);
      });
      searchData = { yandex: ym, soundcloud: sc };
    } else {
      searchData = {
        yandex: Array.isArray(data.yandex) ? data.yandex : [],
        soundcloud: Array.isArray(data.soundcloud) ? data.soundcloud : []
      };
    }
    if (searchTab === 'yandex' && !searchData.yandex.length && searchData.soundcloud.length) {
      searchTab = 'soundcloud';
    } else if (searchTab === 'soundcloud' && !searchData.soundcloud.length && searchData.yandex.length) {
      searchTab = 'yandex';
    }
    renderSearchTracks();
  } catch (_) {
    el.innerHTML = '<div class="empty">Ошибка поиска</div>';
  }
}

async function openArtist(name, source = '', ymId = '', scId = '') {
  const cleanName = String(name || '').trim();
  if (!cleanName) return;
  const activePanel = document.querySelector('.view-panel.active');
  if (activePanel && activePanel.id !== 'view-artist' && activePanel.id !== 'view-album') {
    prevPanelBeforeArtist = activePanel.id;
  }
  showPanel('view-artist');
  $('artistContent').innerHTML = '<div class="empty">Загрузка исполнителя</div>';
  try {
    const params = new URLSearchParams({ name: cleanName });
    if (source) params.set('source', source);
    if (ymId) params.set('ym_id', ymId);
    if (scId) params.set('sc_id', scId);
    const res = await fetch('/api/artist?' + params.toString());
    if (res.status === 401) { window.location.reload(); return; }
    const profile = await res.json();
    currentArtist = profile || { name: cleanName, ym_tracks: [], sc_tracks: [], albums: [] };
    const ym = Array.isArray(currentArtist.ym_tracks) ? currentArtist.ym_tracks : [];
    const sc = Array.isArray(currentArtist.sc_tracks) ? currentArtist.sc_tracks : [];
    artistTab = ym.length ? 'yandex' : (sc.length ? 'soundcloud' : 'yandex');
    renderArtistPage();
  } catch (_) {
    $('artistContent').innerHTML = '<div class="empty">Не удалось загрузить исполнителя</div>';
  }
}

function renderArtistPage() {
  if (!currentArtist) return;
  const ym = Array.isArray(currentArtist.ym_tracks) ? currentArtist.ym_tracks : [];
  const sc = Array.isArray(currentArtist.sc_tracks) ? currentArtist.sc_tracks : [];
  const albums = Array.isArray(currentArtist.albums) ? currentArtist.albums : [];
  const genres = Array.isArray(currentArtist.genres) ? currentArtist.genres.join(' · ') : String(currentArtist.genres || '');
  const avatarSrc = currentArtist.avatar_url ? '/api/cover?url=' + encodeURIComponent(currentArtist.avatar_url) : '';
  const tracks = artistTab === 'soundcloud' ? sc : ym;

  const albumsHtml = albums.length ? `
    <div class="sub-heading">Альбомы и релизы</div>
    <div class="carousel">
      ${albums.map((al, idx) => {
        const cover = al.cover_url ? `<img src="${esc('/api/cover?url=' + encodeURIComponent(al.cover_url))}" alt="" loading="lazy" onerror="_thumbFallback(this)">` : SVG_NOTE;
        return `<button class="album-card" type="button" data-album-idx="${idx}">
          <div class="album-cover">${cover}</div>
          <div class="album-title">${esc(al.title || 'Альбом')}</div>
          <div class="album-year">${esc(al.year || '')}</div>
        </button>`;
      }).join('')}
    </div>` : '';

  const tracksHtml = tracks.length ? tracks.map((t, i) => `
    <div class="item">
      ${thumbHtml(t.cover_url)}
      <div class="item-main" data-atidx="${i}" data-atsrc="${artistTab}">
        <div class="item-title">${esc(t.title || 'Без названия')}</div>
        <div class="item-sub">${esc(t.artist || currentArtist.name || '')}</div>
      </div>
      ${fmtDur(t) ? `<span class="item-dur">${fmtDur(t)}</span>` : ''}
    </div>`).join('') : '<div class="empty">Треков в этом источнике нет</div>';

  $('artistContent').innerHTML = `
    <div class="artist-hero">
      <div class="artist-avatar">
        ${avatarSrc ? `<img src="${esc(avatarSrc)}" alt="" onerror="_avatarFallback(this)">` : SVG_USER}
      </div>
      <div class="artist-name">${esc(currentArtist.name || 'Исполнитель')}</div>
      ${genres ? `<div class="artist-genres">${esc(genres)}</div>` : ''}
      <div class="artist-actions">
        <button class="btn-pill primary" type="button" id="btnArtistPlay">${SVG_PLAY_SM}<span>Слушать</span></button>
        <button class="btn-pill" type="button" id="btnArtistShuffle">${SVG_SHUFFLE_SM}<span>Перемешать</span></button>
      </div>
    </div>
    ${albumsHtml}
    <div class="segmented">
      <button class="seg-btn ${artistTab === 'yandex' ? 'active' : ''}" type="button" data-artist-seg="yandex">Яндекс Музыка · ${ym.length}</button>
      <button class="seg-btn ${artistTab === 'soundcloud' ? 'active' : ''}" type="button" data-artist-seg="soundcloud">SoundCloud · ${sc.length}</button>
    </div>
    <div class="list">${tracksHtml}</div>`;
}

async function openAlbum(album) {
  const aid = album && (album.album_id ?? album.id);
  if (!album || !aid) return;
  currentAlbum = Object.assign({}, album, { id: String(aid), album_id: String(aid) });
  currentAlbumTracks = [];
  showPanel('view-album');
  $('albumContent').innerHTML = '<div class="empty">Загрузка альбома</div>';
  try {
    const params = new URLSearchParams({ id: String(aid), source: String(album.source || 'yandex') });
    const res = await fetch('/api/album?' + params.toString());
    if (res.status === 401) { window.location.reload(); return; }
    const data = await res.json();
    currentAlbumTracks = Array.isArray(data) ? data : (Array.isArray(data.tracks) ? data.tracks : []);
    renderAlbumPage();
  } catch (_) {
    $('albumContent').innerHTML = '<div class="empty">Не удалось загрузить альбом</div>';
  }
}

function renderAlbumPage() {
  const al = currentAlbum || {};
  const cover = al.cover_url ? `<img src="${esc('/api/cover?url=' + encodeURIComponent(al.cover_url))}" alt="" onerror="_thumbFallback(this)">` : SVG_NOTE;
  const rows = currentAlbumTracks.length ? currentAlbumTracks.map((t, i) => `
    <div class="item">
      ${thumbHtml(t.cover_url || al.cover_url)}
      <div class="item-main" data-alb-tidx="${i}">
        <div class="item-title">${esc(t.title || 'Без названия')}</div>
        <div class="item-sub">${esc(t.artist || '')}</div>
      </div>
      ${fmtDur(t) ? `<span class="item-dur">${fmtDur(t)}</span>` : ''}
    </div>`).join('') : '<div class="empty">В альбоме нет треков</div>';

  $('albumContent').innerHTML = `
    <div class="album-header">
      <div class="album-cover">${cover}</div>
      <div class="album-meta">
        <div class="album-meta-title">${esc(al.title || 'Альбом')}</div>
        <div class="album-meta-sub">${esc([al.year, currentAlbumTracks.length + ' треков'].filter(Boolean).join(' · '))}</div>
        <button class="btn-pill primary" type="button" id="btnAlbumPlay">${SVG_PLAY_SM}<span>Слушать альбом</span></button>
      </div>
    </div>
    <div class="list">${rows}</div>`;
}

// Event delegation
document.addEventListener('click', (e) => {
  const artistLink = e.target.closest('[data-open-artist]');
  if (artistLink) {
    e.stopPropagation();
    openArtist(
      artistLink.dataset.openArtist,
      artistLink.dataset.artistSrc || '',
      artistLink.dataset.ymId || '',
      artistLink.dataset.scId || '',
    );
    return;
  }
  const albumCard = e.target.closest('[data-album-idx]');
  if (albumCard && currentArtist && Array.isArray(currentArtist.albums)) {
    openAlbum(currentArtist.albums[Number(albumCard.dataset.albumIdx)]);
    return;
  }
  const segArtist = e.target.closest('[data-artist-seg]');
  if (segArtist) {
    artistTab = segArtist.dataset.artistSeg;
    renderArtistPage();
    return;
  }
  const artistTrack = e.target.closest('[data-atidx]');
  if (artistTrack && currentArtist) {
    sendCmd('play_artist_track', {
      name: currentArtist.name,
      source: artistTrack.dataset.atsrc,
      index: Number(artistTrack.dataset.atidx)
    });
    return;
  }
  const albumTrack = e.target.closest('[data-alb-tidx]');
  if (albumTrack && currentAlbum) {
    sendCmd('play_album_track', {
      album_id: String(currentAlbum.id),
      source: String(currentAlbum.source || 'yandex'),
      index: Number(albumTrack.dataset.albTidx)
    });
    return;
  }
  if (e.target.closest('#btnArtistPlay') && currentArtist) {
    sendCmd('play_artist', { name: currentArtist.name, source: artistTab, shuffle: false });
    return;
  }
  if (e.target.closest('#btnArtistShuffle') && currentArtist) {
    sendCmd('play_artist', { name: currentArtist.name, source: artistTab, shuffle: true });
    return;
  }
  if (e.target.closest('#btnAlbumPlay') && currentAlbum) {
    sendCmd('play_album_track', {
      album_id: String(currentAlbum.id),
      source: String(currentAlbum.source || 'yandex'),
      index: 0
    });
    return;
  }
});

$('npArtist').addEventListener('click', () => {
  const el = $('npArtist');
  if (el.dataset.artist) {
    openArtist(el.dataset.artist, el.dataset.source || '', el.dataset.ymId || '', el.dataset.scId || '');
  }
});
$('btnArtistBack').onclick = () => showPanel(prevPanelBeforeArtist || ('tab-' + activeTab));
$('btnAlbumBack').onclick = () => showPanel('view-artist');

$('queueList').addEventListener('click', (e) => {
  if (e.target.closest('[data-open-artist]')) return;
  const del = e.target.closest('[data-ridx]');
  if (del) {
    sendCmd('remove_queue_index', { index: Number(del.dataset.ridx) });
    return;
  }
  const main = e.target.closest('[data-qidx]');
  if (main) {
    sendCmd('play_queue_index', { index: Number(main.dataset.qidx) });
  }
});

$('playlistList').addEventListener('click', (e) => {
  const main = e.target.closest('[data-pid]');
  if (main) sendCmd('play_playlist', { id: main.dataset.pid });
});

$('searchResults').addEventListener('click', (e) => {
  if (e.target.closest('[data-open-artist]')) return;
  const main = e.target.closest('[data-sid]');
  if (main) {
    sendCmd('play_search_result', {
      id: main.dataset.sid,
      index: Number(main.dataset.sidx),
      source: main.dataset.ssrc
    });
  }
});

$('searchSegYm').onclick = () => { searchTab = 'yandex'; renderSearchTracks(); };
$('searchSegSc').onclick = () => { searchTab = 'soundcloud'; renderSearchTracks(); };

$('searchInput').addEventListener('input', (e) => {
  clearTimeout(searchTimer);
  const q = e.target.value;
  $('btnSearchClear').style.display = q ? 'inline-flex' : 'none';
  searchTimer = setTimeout(() => doSearch(q), 320);
});

$('btnSearchClear').onclick = () => {
  clearTimeout(searchTimer);
  $('searchInput').value = '';
  $('btnSearchClear').style.display = 'none';
  $('searchResultsWrap').style.display = 'none';
  $('searchResults').innerHTML = '';
};

$('btnMute').onclick = () => {
  const cur = Number($('volRange').value || 0);
  const next = cur > 0 ? 0 : (lastNonZeroVol > 0 ? lastNonZeroVol : 70);
  if (cur > 0) lastNonZeroVol = cur;
  $('volRange').value = next;
  $('volVal').textContent = next + '%';
  sendCmd('set_volume', { volume: next });
};

// Controls
$('btnPlay').onclick = () => sendCmd('play_pause');
$('btnPrev').onclick = () => sendCmd('prev');
$('btnNext').onclick = () => sendCmd('next');
$('btnLike').onclick = () => sendCmd('toggle_like');
$('btnShuffle').onclick = () => sendCmd('toggle_shuffle');
$('btnRepeat').onclick = () => sendCmd('toggle_repeat');
$('btnClearQueue').onclick = () => {
  const btn = $('btnClearQueue');
  if (btn.dataset.confirming === '1') {
    clearTimeout(clearQueueConfirmTimer);
    btn.dataset.confirming = '0';
    btn.classList.remove('danger');
    btn.textContent = 'Очистить далее';
    sendCmd('clear_upcoming');
    return;
  }
  btn.dataset.confirming = '1';
  btn.classList.add('danger');
  btn.textContent = 'Точно очистить?';
  clearQueueConfirmTimer = setTimeout(() => {
    btn.dataset.confirming = '0';
    btn.classList.remove('danger');
    btn.textContent = 'Очистить далее';
  }, 3000);
};
$('btnWave').onclick = () => sendCmd('start_wave');

$('seekRange').addEventListener('input', (e) => {
  seeking = true;
  $('curTime').textContent = fmtTime(e.target.value);
});
$('seekRange').addEventListener('change', (e) => {
  seeking = false;
  sendCmd('seek', { position: Number(e.target.value) });
});

$('volRange').addEventListener('input', (e) => {
  volDragging = true;
  $('volVal').textContent = e.target.value + '%';
});
$('volRange').addEventListener('change', (e) => {
  volDragging = false;
  sendCmd('volume', { volume: Number(e.target.value) });
});

// Tabs
document.querySelectorAll('nav button').forEach((btn) => {
  btn.addEventListener('click', () => selectNavTab(btn.dataset.tab));
});

function connectSSE() {
  if (es) { try { es.close(); } catch (_) {} }
  es = new EventSource('/events');
  es.onopen = () => setStatus(true);
  es.onmessage = (ev) => {
    try { renderState(JSON.parse(ev.data)); } catch (_) {}
  };
  es.onerror = () => {
    setStatus(false);
    try { es.close(); } catch (_) {}
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connectSSE, 2000);
  };
}

fetch('/api/state').then((r) => {
  if (r.status === 401) { window.location.reload(); return null; }
  return r.json();
}).then((s) => { if (s) renderState(s); }).catch(() => {});
connectSSE();
loadPlaylists();
</script>
</body>
</html>
""".encode("utf-8")


class _ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class RemoteControlServer(QObject):
    """Thread-safe local HTTP/SSE server powering the SeventeenthCAT mobile PWA."""

    command_received = pyqtSignal(str, dict)
    clients_changed = pyqtSignal(int)

    def __init__(
        self,
        *,
        port: int = DEFAULT_REMOTE_PORT,
        host: str = "0.0.0.0",
        token: str = "",
        pin: str = "",
        search_callback: Optional[Callable[[str], Any]] = None,
        playlists_callback: Optional[Callable[[], list]] = None,
        cover_bytes_callback: Optional[Callable[[str], Any]] = None,
        artist_callback: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        album_tracks_callback: Optional[Callable[[str, str], Any]] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._host = host
        self._port = int(port)
        self._actual_port = 0
        self._token = token.strip() if token else _generate_token()
        self._pin = pin.strip() if pin else _generate_pin()
        self._search_callback = search_callback
        self._playlists_callback = playlists_callback
        self._cover_bytes_callback = cover_bytes_callback
        self._artist_callback = artist_callback
        self._album_tracks_callback = album_tracks_callback

        self._cred_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state_cond = threading.Condition(self._state_lock)
        self._state: dict[str, Any] = {}
        self._state_version = 0

        self._session_id = 0
        self._active_sse_sockets: set = set()
        self._clients_lock = threading.Lock()
        self._client_count = 0

        self._auth_lock = threading.Lock()
        self._auth_failures: dict[str, list[float]] = {}
        self._auth_lockouts: dict[str, float] = {}

        self._cache_lock = threading.Lock()
        self._search_cache: dict[str, dict[str, Any]] = {}
        self._search_cache_ts = 0.0
        self._search_last_list: list[dict[str, Any]] = []
        self._search_last_by_source: dict[str, list[dict[str, Any]]] = {"yandex": [], "soundcloud": []}

        self._artist_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._album_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

        self._stop_event = threading.Event()
        self._server: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    # ------------------------------------------------------------------
    # Properties & credentials
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def actual_port(self) -> int:
        return self._actual_port

    def get_access_url(self) -> str:
        port = self._actual_port or self._port
        return f"http://{detect_local_ip()}:{port}"

    def get_qr_url(self) -> str:
        token = self.get_token()
        return f"{self.get_access_url()}/?t={urllib.parse.quote(token, safe='')}"

    def get_pin(self) -> str:
        with self._cred_lock:
            return self._pin

    def get_token(self) -> str:
        with self._cred_lock:
            return self._token

    def regenerate_credentials(self) -> tuple[str, str]:
        """Rotate both access token and 4-digit PIN, resetting PIN lockouts."""
        new_token = _generate_token()
        new_pin = _generate_pin()
        with self._cred_lock:
            self._token = new_token
            self._pin = new_pin
        with self._auth_lock:
            self._auth_failures.clear()
            self._auth_lockouts.clear()
        return new_token, new_pin

    def client_count(self) -> int:
        with self._clients_lock:
            return self._client_count

    def _adjust_client_count(self, delta: int) -> None:
        with self._clients_lock:
            self._client_count = max(0, self._client_count + delta)
            count = self._client_count
        self.clients_changed.emit(count)

    # ------------------------------------------------------------------
    # State management
    # ------------------------------------------------------------------

    def update_state(self, state_dict: dict[str, Any]) -> None:
        """Thread-safely update cached playback state and wake SSE clients."""
        snapshot = copy.deepcopy(state_dict) if isinstance(state_dict, dict) else {}
        with self._state_cond:
            self._state = snapshot
            self._state_version += 1
            self._state_cond.notify_all()

    def _get_state_snapshot(self) -> tuple[int, dict[str, Any]]:
        with self._state_lock:
            return self._state_version, copy.deepcopy(self._state)

    def _get_accent(self) -> str:
        with self._state_lock:
            return _normalize_accent(self._state.get("accent_1"))

    # ------------------------------------------------------------------
    # Auth helpers
    # ------------------------------------------------------------------

    def _verify_token(self, candidate: str) -> bool:
        if not candidate:
            return False
        with self._cred_lock:
            expected = self._token
        return hmac.compare_digest(candidate, expected)

    def _verify_pin(self, candidate: str) -> bool:
        if not candidate:
            return False
        with self._cred_lock:
            expected = self._pin
        return hmac.compare_digest(candidate, expected)

    def _prune_auth_maps_locked(self, now: float) -> None:
        expired_lockouts = [k for k, v in self._auth_lockouts.items() if v <= now]
        for k in expired_lockouts:
            self._auth_lockouts.pop(k, None)
            self._auth_failures.pop(k, None)
        expired_failures = [
            k for k, ts_list in self._auth_failures.items()
            if not any(now - t < PIN_LOCKOUT_SECONDS for t in ts_list)
        ]
        for k in expired_failures:
            self._auth_failures.pop(k, None)

    def _check_pin_lockout(self, ip: str) -> float:
        now = time.monotonic()
        with self._auth_lock:
            self._prune_auth_maps_locked(now)
            until = self._auth_lockouts.get(ip, 0.0)
            if until > now:
                return until - now
        return 0.0

    def _record_pin_failure(self, ip: str) -> float:
        now = time.monotonic()
        with self._auth_lock:
            self._prune_auth_maps_locked(now)
            attempts = [t for t in self._auth_failures.get(ip, []) if now - t < PIN_LOCKOUT_SECONDS]
            attempts.append(now)
            self._auth_failures[ip] = attempts
            if len(attempts) >= MAX_PIN_ATTEMPTS:
                self._auth_lockouts[ip] = now + PIN_LOCKOUT_SECONDS
                self._auth_failures.pop(ip, None)
                return PIN_LOCKOUT_SECONDS
        return 0.0

    def _clear_pin_failures(self, ip: str) -> None:
        with self._auth_lock:
            self._auth_failures.pop(ip, None)
            self._auth_lockouts.pop(ip, None)

    # ------------------------------------------------------------------
    # Caches & command enrichment
    # ------------------------------------------------------------------

    def _cache_search_results(
        self, yandex: list[dict[str, Any]], soundcloud: list[dict[str, Any]], combined: list[dict[str, Any]]
    ) -> None:
        now = time.monotonic()
        by_id: dict[str, dict[str, Any]] = {}
        for entry in combined:
            key = str(entry.get("id") if entry.get("id") not in (None, "") else entry.get("_cache_id", ""))
            if key:
                by_id[key] = entry
        with self._cache_lock:
            self._search_cache = by_id
            self._search_last_list = combined
            self._search_last_by_source = {"yandex": yandex, "soundcloud": soundcloud}
            self._search_cache_ts = now

    def _cache_artist_profile(self, name: str, profile: dict[str, Any]) -> None:
        key = name.strip().casefold()
        with self._cache_lock:
            self._artist_cache[key] = (time.monotonic(), copy.deepcopy(profile))
            if len(self._artist_cache) > 30:
                oldest = min(self._artist_cache.items(), key=lambda kv: kv[1][0])[0]
                self._artist_cache.pop(oldest, None)

    def _cache_album_tracks(self, album_id: str, source: str, tracks: list[dict[str, Any]]) -> None:
        key = f"{source.strip().lower()}:{album_id.strip()}"
        with self._cache_lock:
            self._album_cache[key] = (time.monotonic(), copy.deepcopy(tracks))
            if len(self._album_cache) > 30:
                oldest = min(self._album_cache.items(), key=lambda kv: kv[1][0])[0]
                self._album_cache.pop(oldest, None)

    def _enrich_command_payload(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(payload)
        now = time.monotonic()

        if action == "play_search_result":
            if isinstance(enriched.get("track"), dict):
                return enriched
            with self._cache_lock:
                if now - self._search_cache_ts > CACHE_TTL_SECONDS:
                    return enriched
                track_id = enriched.get("id")
                if track_id is not None and str(track_id) in self._search_cache:
                    enriched["track"] = copy.deepcopy(self._search_cache[str(track_id)])
                    return enriched
                idx = enriched.get("index")
                src = str(enriched.get("source") or "").strip().lower()
                if isinstance(idx, int):
                    bucket = self._search_last_by_source.get(src) if src in ("yandex", "soundcloud") else self._search_last_list
                    if bucket and 0 <= idx < len(bucket):
                        enriched["track"] = copy.deepcopy(bucket[idx])
            return enriched

        if action in ("play_artist", "play_artist_track"):
            name_key = str(enriched.get("name") or "").strip().casefold()
            src = str(enriched.get("source") or "yandex").strip().lower()
            if src in ("ym", "yandex"):
                tracks_key = "ym_tracks"
            else:
                tracks_key = "sc_tracks"
            with self._cache_lock:
                cached = self._artist_cache.get(name_key)
                if cached and now - cached[0] <= CACHE_TTL_SECONDS:
                    profile = cached[1]
                    tracks = profile.get(tracks_key) or []
                    if action == "play_artist" and "tracks" not in enriched:
                        enriched["tracks"] = copy.deepcopy(tracks)
                    elif action == "play_artist_track" and "track" not in enriched:
                        idx = enriched.get("index")
                        if isinstance(idx, int) and 0 <= idx < len(tracks):
                            enriched["track"] = copy.deepcopy(tracks[idx])
                            enriched.setdefault("tracks", copy.deepcopy(tracks))
            return enriched

        if action == "play_album_track":
            album_id = str(enriched.get("album_id") or enriched.get("id") or "").strip()
            src = str(enriched.get("source") or "yandex").strip().lower()
            key = f"{src}:{album_id}"
            with self._cache_lock:
                cached = self._album_cache.get(key)
                if cached and now - cached[0] <= CACHE_TTL_SECONDS:
                    tracks = cached[1]
                    enriched.setdefault("tracks", copy.deepcopy(tracks))
                    idx = enriched.get("index", 0)
                    if isinstance(idx, int) and 0 <= idx < len(tracks) and "track" not in enriched:
                        enriched["track"] = copy.deepcopy(tracks[idx])
            return enriched

        return enriched

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> tuple[bool, str]:
        """Bind and start the HTTP server thread."""
        if self._running and self._server is not None:
            return True, self.get_access_url()

        self._stop_event.clear()
        with self._clients_lock:
            self._session_id += 1
        handler_cls = self._make_handler_class()
        try:
            server = _ReusableThreadingHTTPServer((self._host, self._port), handler_cls)
        except OSError as exc:
            logger.error("Failed to bind remote control server on %s:%s: %s", self._host, self._port, exc)
            return False, str(exc)

        self._server = server
        self._actual_port = int(server.server_address[1])
        self._running = True
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="RemoteControlServer",
            daemon=True,
        )
        self._thread.start()
        url = self.get_access_url()
        logger.info("Remote control server started at %s", url)
        return True, url

    def stop(self) -> None:
        """Stop SSE streams, shut down the HTTP server, and join its thread."""
        self._stop_event.set()
        with self._state_cond:
            self._state_cond.notify_all()

        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        self._running = False

        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

            self._stop_event.set()
        with self._clients_lock:
            stale_sockets = list(self._active_sse_sockets)
            self._active_sse_sockets.clear()
            changed = self._client_count != 0
            self._client_count = 0
        for sock in stale_sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        if changed:
            self.clients_changed.emit(0)

    # ------------------------------------------------------------------
    # HTTP Handler
    # ------------------------------------------------------------------

    def _make_handler_class(self) -> type[http.server.BaseHTTPRequestHandler]:
        owner = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 10

            def log_message(self, fmt: str, *args: Any) -> None:
                logger.debug("RemoteHTTP %s - " + fmt, self.address_string(), *args)

            def _send_bytes(
                self,
                status: int,
                body: bytes,
                content_type: str,
                extra_headers: Optional[list[tuple[str, str]]] = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for key, val in extra_headers:
                        self.send_header(key, val)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _send_json(
                self,
                status: int,
                payload: Any,
                extra_headers: Optional[list[tuple[str, str]]] = None,
            ) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, body, "application/json; charset=utf-8", extra_headers)

            def _extract_auth_token(self) -> str:
                header_token = self.headers.get("X-Remote-Token", "").strip()
                if header_token:
                    return header_token
                cookie_header = self.headers.get("Cookie", "")
                if cookie_header:
                    jar = http.cookies.SimpleCookie()
                    try:
                        jar.load(cookie_header)
                    except http.cookies.CookieError:
                        return ""
                    morsel = jar.get(COOKIE_NAME)
                    if morsel is not None:
                        return morsel.value
                return ""

            def _is_authenticated(self) -> bool:
                return owner._verify_token(self._extract_auth_token())

            def _auth_cookie_header(self) -> tuple[str, str]:
                token = owner.get_token()
                return (
                    "Set-Cookie",
                    f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Lax; Path=/",
                )

            def _read_json_body(self) -> Optional[dict[str, Any]]:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return None
                if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                    self._send_json(413, {"error": "Request body too large"})
                    return None
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "Invalid JSON"})
                    return None
                if not isinstance(data, dict):
                    self._send_json(400, {"error": "JSON object expected"})
                    return None
                return data

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

                if path == "/manifest.json":
                    self._send_bytes(200, _MANIFEST_JSON, "application/manifest+json; charset=utf-8")
                    return

                if path == "/icon.png":
                    icon_path = _resolve_icon_path()
                    if icon_path is not None:
                        try:
                            data = icon_path.read_bytes()
                            self._send_bytes(
                                200,
                                data,
                                "image/png",
                                [("Cache-Control", "public, max-age=86400")],
                            )
                            return
                        except OSError:
                            pass
                    self._send_bytes(200, _FALLBACK_ICON_PNG, "image/png")
                    return

                if path == "/":
                    token_list = query.get("t")
                    if token_list:
                        candidate = token_list[0]
                        if owner._verify_token(candidate):
                            self.send_response(302)
                            self.send_header("Location", "/")
                            ck, cv = self._auth_cookie_header()
                            self.send_header(ck, cv)
                            self.send_header("Content-Length", "0")
                            self.send_header("Cache-Control", "no-store")
                            self.end_headers()
                            return
                        body = _build_pin_page(owner._get_accent(), "Ссылка устарела — введите PIN-код")
                        self._send_bytes(401, body, "text/html; charset=utf-8")
                        return

                    if not self._is_authenticated():
                        body = _build_pin_page(owner._get_accent())
                        self._send_bytes(200, body, "text/html; charset=utf-8")
                        return

                    self._send_bytes(200, _APP_HTML, "text/html; charset=utf-8")
                    return

                if not self._is_authenticated():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                if path == "/api/state":
                    _, snapshot = owner._get_state_snapshot()
                    self._send_json(200, snapshot)
                    return

                if path == "/events":
                    self._handle_sse()
                    return

                if path == "/api/cover":
                    self._handle_cover(query)
                    return

                if path == "/api/search":
                    self._handle_search(query)
                    return

                if path == "/api/artist":
                    self._handle_artist(query)
                    return

                if path == "/api/album":
                    self._handle_album(query)
                    return

                if path == "/api/playlists":
                    self._handle_playlists()
                    return

                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path

                if path == "/api/auth":
                    self._handle_auth()
                    return

                if not self._is_authenticated():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                if path == "/api/command":
                    self._handle_command()
                    return

                self._send_json(404, {"error": "Not found"})

            def _handle_auth(self) -> None:
                client_ip = self.client_address[0]
                remaining = owner._check_pin_lockout(client_ip)
                if remaining > 0:
                    wait_sec = max(1, int(round(remaining)))
                    self._send_json(
                        429,
                        {"error": f"Слишком много попыток. Повторите через {wait_sec} с"},
                        [("Retry-After", str(wait_sec))],
                    )
                    return

                data = self._read_json_body()
                if data is None:
                    return
                pin = str(data.get("pin", "")).strip()
                if owner._verify_pin(pin):
                    owner._clear_pin_failures(client_ip)
                    self._send_json(200, {"ok": True}, [self._auth_cookie_header()])
                    return

                lockout = owner._record_pin_failure(client_ip)
                if lockout > 0:
                    wait_sec = int(round(lockout))
                    self._send_json(
                        429,
                        {"error": f"Слишком много попыток. Повторите через {wait_sec} с"},
                        [("Retry-After", str(wait_sec))],
                    )
                    return

                self._send_json(401, {"error": "Неверный PIN-код"})

            def _handle_command(self) -> None:
                data = self._read_json_body()
                if data is None:
                    return
                action = str(data.get("action", "")).strip()
                if action not in ALLOWED_COMMANDS:
                    self._send_json(400, {"error": f"Unknown action: {action}"})
                    return
                payload = data.get("payload")
                if payload is None:
                    payload = {}
                if not isinstance(payload, dict):
                    self._send_json(400, {"error": "payload must be an object"})
                    return
                payload = owner._enrich_command_payload(action, payload)
                if action in ("play_search_result", "play_artist_track", "play_album_track") and not isinstance(payload.get("track"), dict):
                    self._send_json(410, {"ok": False, "code": "cache_expired", "error": "Список устарел, обновите страницу"})
                    return
                if action == "play_artist" and not isinstance(payload.get("tracks"), list):
                    self._send_json(410, {"ok": False, "code": "cache_expired", "error": "Список устарел, обновите страницу"})
                    return
                owner.command_received.emit(action, payload)
                self._send_json(200, {"ok": True, "action": action})

            @staticmethod
            def _sniff_image_content_type(raw: bytes) -> Optional[str]:
                if raw.startswith(b"\xff\xd8\xff"):
                    return "image/jpeg"
                if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    return "image/png"
                if raw.startswith((b"GIF87a", b"GIF89a")):
                    return "image/gif"
                if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                    return "image/webp"
                if raw.startswith(b"BM"):
                    return "image/bmp"
                return None

            def _handle_cover(self, query: dict[str, list[str]]) -> None:
                url = (query.get("url") or [""])[0].strip()
                cb = owner._cover_bytes_callback
                if not url or cb is None:
                    self._send_bytes(404, b"", "text/plain")
                    return
                scheme = urllib.parse.urlsplit(url).scheme.lower()
                if scheme not in ("http", "https"):
                    self._send_bytes(400, b"", "text/plain")
                    return
                try:
                    result = cb(url)
                except Exception as exc:
                    logger.debug("Cover callback failed: %s", exc)
                    self._send_bytes(404, b"", "text/plain")
                    return
                if not result:
                    self._send_bytes(404, b"", "text/plain")
                    return
                if isinstance(result, tuple) and len(result) == 2:
                    raw, _ctype = result
                else:
                    raw = result
                if not isinstance(raw, (bytes, bytearray)) or len(raw) == 0:
                    self._send_bytes(404, b"", "text/plain")
                    return
                raw_bytes = bytes(raw)
                content_type = self._sniff_image_content_type(raw_bytes)
                if not content_type:
                    self._send_bytes(404, b"", "text/plain")
                    return
                self._send_bytes(
                    200,
                    raw_bytes,
                    content_type,
                    [("Cache-Control", "private, max-age=300")],
                )

            def _handle_search(self, query: dict[str, list[str]]) -> None:
                q = (query.get("q") or [""])[0].strip()
                if not q:
                    self._send_json(200, {"query": "", "yandex": [], "soundcloud": [], "results": []})
                    return
                cb = owner._search_callback
                if cb is None:
                    self._send_json(200, {"query": q, "yandex": [], "soundcloud": [], "results": []})
                    return
                try:
                    raw = cb(q)
                except Exception as exc:
                    logger.warning("Remote search callback failed: %s", exc)
                    self._send_json(500, {"error": "Search failed"})
                    return
                yandex, soundcloud, combined = _split_search_results(raw)
                owner._cache_search_results(yandex, soundcloud, combined)
                self._send_json(200, {
                    "query": q,
                    "yandex": yandex,
                    "soundcloud": soundcloud,
                    "results": combined,
                })

            def _handle_artist(self, query: dict[str, list[str]]) -> None:
                name = (query.get("name") or [""])[0].strip()
                if not name:
                    self._send_json(400, {"error": "name is required"})
                    return
                ym_id = (query.get("ym_artist_id") or query.get("ym_id") or [""])[0].strip()
                sc_id = (query.get("sc_user_id") or query.get("sc_id") or [""])[0].strip()
                meta = {
                    "source": (query.get("source") or [""])[0].strip(),
                    "ym_id": ym_id,
                    "sc_id": sc_id,
                    "ym_artist_id": ym_id,
                    "sc_user_id": sc_id,
                }
                cb = owner._artist_callback
                if cb is None:
                    profile = {
                        "name": name,
                        "avatar_url": "",
                        "source": meta["source"],
                        "genres": [],
                        "albums": [],
                        "ym_tracks": [],
                        "sc_tracks": [],
                    }
                    self._send_json(200, profile)
                    return
                try:
                    raw = cb(name, meta) or {}
                except Exception as exc:
                    logger.warning("Remote artist callback failed: %s", exc)
                    self._send_json(500, {"error": "Artist lookup failed"})
                    return
                profile = {
                    "name": raw.get("name") or name,
                    "avatar_url": raw.get("avatar_url") or "",
                    "source": raw.get("source") or meta["source"],
                    "genres": list(raw.get("genres") or []),
                    "albums": list(raw.get("albums") or []),
                    "ym_tracks": list(raw.get("ym_tracks") or []),
                    "sc_tracks": list(raw.get("sc_tracks") or []),
                }
                owner._cache_artist_profile(profile["name"], profile)
                if profile["name"].strip().casefold() != name.casefold():
                    owner._cache_artist_profile(name, profile)
                self._send_json(200, profile)

            def _handle_album(self, query: dict[str, list[str]]) -> None:
                album_id = (query.get("id") or [""])[0].strip()
                source = (query.get("source") or ["yandex"])[0].strip() or "yandex"
                if not album_id:
                    self._send_json(400, {"error": "id is required"})
                    return
                cb = owner._album_tracks_callback
                if cb is None:
                    self._send_json(200, {"id": album_id, "source": source, "tracks": []})
                    return
                try:
                    raw = cb(album_id, source) or []
                except Exception as exc:
                    logger.warning("Remote album callback failed: %s", exc)
                    self._send_json(500, {"error": "Album lookup failed"})
                    return
                tracks = list(raw) if not isinstance(raw, dict) else list(raw.get("tracks") or [])
                owner._cache_album_tracks(album_id, source, tracks)
                self._send_json(200, {"id": album_id, "source": source, "tracks": tracks})

            def _handle_playlists(self) -> None:
                cb = owner._playlists_callback
                if cb is None:
                    self._send_json(200, [])
                    return
                try:
                    items = cb() or []
                except Exception as exc:
                    logger.warning("Remote playlists callback failed: %s", exc)
                    self._send_json(500, {"error": "Playlists failed"})
                    return
                self._send_json(200, list(items))

            def _handle_sse(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.close_connection = True
                try:
                    self.connection.settimeout(None)
                except Exception:
                    pass

                session_id = owner._session_id
                with owner._clients_lock:
                    owner._active_sse_sockets.add(self.connection)
                owner._adjust_client_count(1)
                last_version = -1
                last_keepalive = time.monotonic()
                try:
                    while not owner._stop_event.is_set():
                        with owner._state_cond:
                            if owner._state_version == last_version:
                                owner._state_cond.wait(timeout=SSE_WAIT_INTERVAL)
                            if owner._stop_event.is_set():
                                break
                            version = owner._state_version
                            snapshot = copy.deepcopy(owner._state) if version != last_version else None

                        if snapshot is not None:
                            last_version = version
                            data = json.dumps(snapshot, ensure_ascii=False)
                            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            last_keepalive = time.monotonic()
                        elif time.monotonic() - last_keepalive >= SSE_KEEPALIVE_SECONDS:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_keepalive = time.monotonic()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    should_emit = False
                    with owner._clients_lock:
                        owner._active_sse_sockets.discard(self.connection)
                        if owner._session_id == session_id:
                            owner._client_count = max(0, owner._client_count - 1)
                            count = owner._client_count
                            should_emit = True
                    if should_emit:
                        owner.clients_changed.emit(count)

        return _Handler
