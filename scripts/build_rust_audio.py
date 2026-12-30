"""Build the Rust audio core (`cat_audio_core.pyd`) for the current Python interpreter."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRATE_DIR = ROOT / "rust" / "cat_audio_core"
TARGET_DLL = CRATE_DIR / "target" / "release" / "cat_audio_core.dll"
OUT_PYD = ROOT / "cat_audio_core.pyd"


def main() -> int:
    env = os.environ.copy()
    cargo_bin = Path.home() / ".cargo" / "bin"
    cargo_exe = "cargo"
    if cargo_bin.is_dir():
        env["PATH"] = f"{cargo_bin}{os.pathsep}{env.get('PATH', '')}"
        candidate = cargo_bin / ("cargo.exe" if sys.platform == "win32" else "cargo")
        if candidate.is_file():
            cargo_exe = str(candidate)
    env["PYO3_PYTHON"] = sys.executable

    res = subprocess.run(
        [cargo_exe, "build", "--release"],
        cwd=str(CRATE_DIR),
        env=env,
    )
    if res.returncode != 0:
        return res.returncode

    if not TARGET_DLL.is_file():
        print(f"ERROR: built DLL not found at {TARGET_DLL}", file=sys.stderr)
        return 1

    shutil.copy2(TARGET_DLL, OUT_PYD)
    print(f"Built {OUT_PYD} ({OUT_PYD.stat().st_size} bytes)")
    smoke = subprocess.run(
        [sys.executable, "-c", "import cat_audio_core; print(cat_audio_core.engine_info())"],
        cwd=str(ROOT),
    )
    return smoke.returncode


if __name__ == "__main__":
    raise SystemExit(main())
