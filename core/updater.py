"""GitHub Releases update checker, streaming downloader, and PowerShell installer."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import requests
from packaging.version import InvalidVersion, Version

from .version import APP_VERSION, GITHUB_OWNER, GITHUB_REPO

logger = logging.getLogger(__name__)

_DEFAULT_EXE_NAME = "SeventeethCAT.exe"
_CHUNK_SIZE = 64 * 1024
_USER_AGENT = f"{GITHUB_REPO}/{APP_VERSION}"


@dataclass
class UpdateInfo:
    has_update: bool
    current_version: str
    latest_version: str
    release_notes: str
    download_url: str
    asset_name: str
    asset_size: int
    html_url: str
    error: str = ""
    asset_sha256: str = ""
    checksum_url: str = ""


_SHA256_HEX_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")


def _extract_sha256_digest(value: str) -> str:
    """Extract a normalized 64-char lowercase SHA-256 hex digest if present."""
    raw = str(value or "").strip()
    if raw.lower().startswith("sha256:"):
        raw = raw.split(":", 1)[1].strip()
    if len(raw) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        return raw.lower()
    return ""


def verify_file_sha256(path: Path, expected_hex: str) -> bool:
    """Return True if the file's SHA-256 matches ``expected_hex`` (constant-time)."""
    expected = _extract_sha256_digest(expected_hex)
    if not expected:
        return False
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            hasher.update(chunk)
    return hmac.compare_digest(hasher.hexdigest().lower(), expected)


def _build_proxies(proxy: str) -> Optional[dict[str, str]]:
    proxy = (proxy or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _normalize_tag(tag: str) -> str:
    return str(tag or "").strip().lstrip("vV")


def _find_checksum_url(assets: list[dict], asset_name: str) -> str:
    """Find a companion SHA-256 checksum asset URL if published alongside the release."""
    target_lower = (asset_name or "").lower()
    fallback_url = ""
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        name_lower = name.lower()
        if not name_lower or not url:
            continue
        if name_lower.endswith((".sha256", ".sha256.txt")) or "sha256sum" in name_lower:
            if target_lower and target_lower in name_lower:
                return url
            if not fallback_url:
                fallback_url = url
    return fallback_url


def _resolve_expected_sha256(update_info: UpdateInfo, proxy: str = "") -> str:
    """Resolve expected SHA-256 digest from API metadata or companion checksum file."""
    direct = _extract_sha256_digest(update_info.asset_sha256)
    if direct:
        return direct
    if not update_info.checksum_url:
        return ""
    try:
        with requests.get(
            update_info.checksum_url,
            headers={"User-Agent": _USER_AGENT},
            proxies=_build_proxies(proxy),
            stream=True,
            timeout=(10, 10),
        ) as resp:
            resp.raise_for_status()
            buf = bytearray()
            for chunk in resp.iter_content(chunk_size=4096):
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > 64 * 1024:
                    logger.warning("Checksum file exceeds 64 KB limit: %s", update_info.checksum_url)
                    return ""
            text = buf.decode("utf-8", errors="ignore")
    except Exception as exc:
        logger.warning("Failed to fetch checksum file %s: %s", update_info.checksum_url, exc)
        return ""

    target_lower = (update_info.asset_name or "").lower()
    candidates: list[str] = []
    for line in text.splitlines():
        match = _SHA256_HEX_RE.search(line)
        if not match:
            continue
        digest = match.group(1).lower()
        candidates.append(digest)
        if target_lower and target_lower in line.lower():
            return digest
    if len(candidates) == 1:
        return candidates[0]
    return ""


def _select_zip_asset(assets: list[dict]) -> tuple[str, str, int, str, str]:
    """Select best .zip release asset, preferring one containing 'win64'."""
    zip_candidates: list[dict] = []
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name.lower().endswith(".zip") or not url:
            continue
        zip_candidates.append(asset)

    if not zip_candidates:
        return "", "", 0, "", ""

    preferred = next(
        (a for a in zip_candidates if "win64" in str(a.get("name") or "").lower()),
        zip_candidates[0],
    )
    asset_name = str(preferred.get("name") or "")
    asset_sha256 = _extract_sha256_digest(str(preferred.get("digest") or ""))
    checksum_url = _find_checksum_url(assets, asset_name)
    return (
        str(preferred.get("browser_download_url") or ""),
        asset_name,
        int(preferred.get("size") or 0),
        asset_sha256,
        checksum_url,
    )


def check_for_update(
    current_version: str = APP_VERSION,
    proxy: str = "",
    timeout: int = 10,
) -> UpdateInfo:
    """Query GitHub Releases API for the latest release and compare versions."""
    api_url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
    fallback_html = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": _USER_AGENT,
    }

    try:
        response = requests.get(
            api_url,
            headers=headers,
            proxies=_build_proxies(proxy),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        logger.warning("Update check failed: %s", exc)
        return UpdateInfo(
            has_update=False,
            current_version=current_version,
            latest_version=current_version,
            release_notes="",
            download_url="",
            asset_name="",
            asset_size=0,
            html_url=fallback_html,
            error=str(exc),
        )

    tag_name = str(payload.get("tag_name") or "").strip()
    latest_version = _normalize_tag(tag_name) or current_version
    release_notes = str(payload.get("body") or "").strip()
    html_url = str(payload.get("html_url") or fallback_html).strip()
    download_url, asset_name, asset_size, asset_sha256, checksum_url = _select_zip_asset(
        payload.get("assets") or []
    )

    try:
        has_update = Version(latest_version) > Version(_normalize_tag(current_version))
    except InvalidVersion as exc:
        logger.warning("Invalid release version tag %r (current %r): %s", tag_name, current_version, exc)
        return UpdateInfo(
            has_update=False,
            current_version=current_version,
            latest_version=latest_version,
            release_notes=release_notes,
            download_url=download_url,
            asset_name=asset_name,
            asset_size=asset_size,
            html_url=html_url,
            error=f"Invalid version: {exc}",
            asset_sha256=asset_sha256,
            checksum_url=checksum_url,
        )

    return UpdateInfo(
        has_update=has_update,
        current_version=current_version,
        latest_version=latest_version,
        release_notes=release_notes,
        download_url=download_url,
        asset_name=asset_name,
        asset_size=asset_size,
        html_url=html_url,
        error="",
        asset_sha256=asset_sha256,
        checksum_url=checksum_url,
    )


def download_update(
    update_info: UpdateInfo,
    dest_dir: Path | None = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    proxy: str = "",
) -> Path:
    """Download the release .zip archive with streaming progress and CRC verification."""
    if not update_info.download_url:
        raise ValueError("UpdateInfo does not contain a download_url")

    if dest_dir is None:
        target_dir = Path(tempfile.mkdtemp(prefix="seventeenthcat_update_"))
    else:
        target_dir = Path(dest_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

    raw_name = Path(update_info.asset_name or f"{GITHUB_REPO}-{update_info.latest_version}.zip").name
    if not raw_name.lower().endswith(".zip"):
        raw_name = f"{raw_name}.zip"
    target_path = target_dir / raw_name

    headers = {"User-Agent": _USER_AGENT}
    try:
        with requests.get(
            update_info.download_url,
            headers=headers,
            proxies=_build_proxies(proxy),
            stream=True,
            timeout=(10, 60),
        ) as response:
            response.raise_for_status()
            header_total = response.headers.get("Content-Length")
            total_bytes = int(header_total) if header_total and header_total.isdigit() else int(update_info.asset_size or 0)
            downloaded = 0
            hasher = hashlib.sha256()

            with open(target_path, "wb") as handle:
                for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Update download cancelled")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total_bytes)

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Update download cancelled")

        # Verify SHA-256 checksum when published by GitHub Release metadata.
        expected_sha256 = _resolve_expected_sha256(update_info, proxy=proxy)
        if expected_sha256:
            actual_sha256 = hasher.hexdigest().lower()
            if not hmac.compare_digest(actual_sha256, expected_sha256):
                raise ValueError(f"SHA-256 checksum mismatch for {raw_name}")
        else:
            logger.warning("No SHA-256 digest published for %s; relying on HTTPS + ZIP CRC", raw_name)

        # Verify ZIP archive integrity before handing it to the installer.
        with zipfile.ZipFile(target_path, "r") as zf:
            corrupt_member = zf.testzip()
            if corrupt_member is not None:
                raise zipfile.BadZipFile(f"Corrupt archive entry: {corrupt_member}")

        return target_path
    except Exception:
        try:
            if target_path.exists():
                target_path.unlink()
        except OSError:
            pass
        raise


def _ps_quote(value: str | Path) -> str:
    """Wrap a value in PowerShell single quotes, escaping embedded single quotes."""
    return "'" + str(value).replace("'", "''") + "'"


def generate_update_script(
    staging_dir: Path,
    app_dir: Path,
    pid: int,
    exe_name: str = _DEFAULT_EXE_NAME,
) -> str:
    """Generate a self-deleting PowerShell script to safely swap app binaries.

    Preserves ``README.txt`` inside ``app_dir`` and never touches user data in
    ``%USERPROFILE%\\.seventeenth_cat``. Rolls back from ``_update_backup``
    if any error occurs during replacement.
    """
    staging_lit = _ps_quote(Path(staging_dir))
    app_lit = _ps_quote(Path(app_dir))
    exe_lit = _ps_quote(exe_name)
    pid_int = int(pid)

    return f"""$ErrorActionPreference = 'Stop'
$stagingDir = {staging_lit}
$appDir = {app_lit}
$exeName = {exe_lit}
$targetPid = {pid_int}
$backupDir = Join-Path $appDir '_update_backup'
$scriptPath = $MyInvocation.MyCommand.Path
$exePath = Join-Path $appDir $exeName
$internalDir = Join-Path $appDir '_internal'
$newExePath = Join-Path $stagingDir $exeName
$newInternalDir = Join-Path $stagingDir '_internal'
$backupExePath = Join-Path $backupDir $exeName
$backupInternalDir = Join-Path $backupDir '_internal'
$logDir = Join-Path $env:USERPROFILE '.seventeenth_cat'
$logFile = Join-Path $logDir 'update_error.log'

function Write-UpdateError([string]$message) {{
    try {{
        if (-not (Test-Path -LiteralPath $logDir)) {{
            New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        }}
        $stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        Add-Content -LiteralPath $logFile -Value "[$stamp] $message" -Encoding UTF8
    }}
    catch {{
    }}
}}

# 1. Wait up to 20 seconds for the running process to exit.
$exited = $false
$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {{
    $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    if ($null -eq $proc) {{
        $exited = $true
        break
    }}
    Start-Sleep -Milliseconds 250
}}

if (-not $exited) {{
    Write-UpdateError "Update aborted: process PID $targetPid did not exit within 20 seconds."
    if (Test-Path -LiteralPath $stagingDir) {{
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
    }}
    if ($scriptPath -and (Test-Path -LiteralPath $scriptPath)) {{
        Remove-Item -LiteralPath $scriptPath -Force -ErrorAction SilentlyContinue
    }}
    exit 1
}}

# 2. Backup current executable and _internal directory.
if (Test-Path -LiteralPath $backupDir) {{
    Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
}}
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

$succeeded = $false
$rolledBack = $false
try {{
    if (Test-Path -LiteralPath $exePath) {{
        Copy-Item -LiteralPath $exePath -Destination $backupExePath -Force
    }}
    if (Test-Path -LiteralPath $internalDir) {{
        Copy-Item -LiteralPath $internalDir -Destination $backupInternalDir -Recurse -Force
    }}

    # 3. Replace exe_name and _internal from staging_dir.
    #    README.txt is preserved and %USERPROFILE%\\.seventeenth_cat is never touched.
    if (-not (Test-Path -LiteralPath $newExePath)) {{
        throw "New executable not found: $newExePath"
    }}
    if (Test-Path -LiteralPath $internalDir) {{
        Remove-Item -LiteralPath $internalDir -Recurse -Force
    }}
    Copy-Item -LiteralPath $newExePath -Destination $exePath -Force
    if (Test-Path -LiteralPath $newInternalDir) {{
        Copy-Item -LiteralPath $newInternalDir -Destination $internalDir -Recurse -Force
    }}

    $succeeded = $true
}}
catch {{
    $updateErr = $_.Exception.Message
    Write-UpdateError "Update failed: $updateErr"
    # 4. Roll back from _update_backup on any exception.
    try {{
        if (Test-Path -LiteralPath $backupExePath) {{
            Copy-Item -LiteralPath $backupExePath -Destination $exePath -Force
        }}
        if (Test-Path -LiteralPath $backupInternalDir) {{
            if (Test-Path -LiteralPath $internalDir) {{
                Remove-Item -LiteralPath $internalDir -Recurse -Force -ErrorAction SilentlyContinue
            }}
            Copy-Item -LiteralPath $backupInternalDir -Destination $internalDir -Recurse -Force
        }}
        $rolledBack = $true
        Write-UpdateError "Rollback succeeded; backup restored."
    }}
    catch {{
        $rollbackErr = $_.Exception.Message
        Write-UpdateError "Rollback FAILED: $rollbackErr. Backup preserved at $backupDir"
    }}
}}
finally {{
    # 5. Clean up staging dir; preserve backup dir if rollback failed.
    if (($succeeded -or $rolledBack) -and (Test-Path -LiteralPath $backupDir)) {{
        Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
    }}
    if (Test-Path -LiteralPath $stagingDir) {{
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
    }}
}}

if (Test-Path -LiteralPath $exePath) {{
    Start-Process -FilePath $exePath -WorkingDirectory $appDir
}}

# Self-delete the updater script.
if ($scriptPath -and (Test-Path -LiteralPath $scriptPath)) {{
    Remove-Item -LiteralPath $scriptPath -Force -ErrorAction SilentlyContinue
}}
"""


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract zip archive while rejecting path traversal entries."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = (dest_resolved / member.filename).resolve()
            if dest_resolved != member_path and dest_resolved not in member_path.parents:
                raise ValueError(f"Unsafe path in update archive: {member.filename}")
        zf.extractall(dest_resolved)


def _locate_staging_root(extract_dir: Path, exe_name: str) -> Path:
    """Locate the directory containing both ``exe_name`` and ``_internal``."""
    direct_exe = extract_dir / exe_name
    direct_internal = extract_dir / "_internal"
    if direct_exe.is_file() and direct_internal.is_dir():
        return extract_dir

    for exe_candidate in extract_dir.rglob(exe_name):
        parent = exe_candidate.parent
        if (parent / "_internal").is_dir():
            return parent

    raise FileNotFoundError(
        f"Update archive does not contain both '{exe_name}' and '_internal' directory"
    )


def prepare_and_launch_install(
    zip_path: Path,
    app_dir: Path,
    pid: int | None = None,
    exe_name: str = _DEFAULT_EXE_NAME,
) -> Path:
    """Extract update zip, write ``apply_update.ps1``, and launch it detached."""
    zip_path = Path(zip_path)
    app_dir = Path(app_dir)
    if pid is None:
        pid = os.getpid()

    extract_dir = Path(tempfile.mkdtemp(prefix="seventeenthcat_stage_"))
    _safe_extract_zip(zip_path, extract_dir)
    staging_root = _locate_staging_root(extract_dir, exe_name)

    script_text = generate_update_script(
        staging_dir=staging_root,
        app_dir=app_dir,
        pid=pid,
        exe_name=exe_name,
    )
    script_path = extract_dir.parent / f"apply_update_{os.getpid()}.ps1"
    # UTF-8 with BOM so Windows PowerShell 5.1 parses Cyrillic paths reliably.
    script_path.write_text(script_text, encoding="utf-8-sig")

    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    subprocess.Popen(
        [
            "powershell.exe",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creation_flags,
    )
    return script_path
