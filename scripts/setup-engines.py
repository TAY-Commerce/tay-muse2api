"""Install the Muse gateway (vendor/muse2api) and Chromium (vendor/browsers).

  python scripts/setup-engines.py

Needs git and uv. Safe to run again: finished parts are skipped.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VENDOR = REPO / "vendor"
MUSE_COMMIT = "c975324ad7e62af2fc8f0490cedd23937a4613d2"


def run(*cmd, cwd: Path = VENDOR, **env) -> None:
    print("+", *cmd, flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True, env={**os.environ, **env})


def clone(name: str, url: str, commit: str) -> Path:
    d = VENDOR / name
    if not (d / ".git").is_dir():
        run("git", "-c", "core.autocrlf=false", "clone", "--quiet", "--config", "core.autocrlf=false", url, d)
        run("git", "checkout", "--quiet", "--detach", commit, cwd=d)
    return d


def main() -> None:
    VENDOR.mkdir(exist_ok=True)
    fresh = not (VENDOR / "muse2api" / ".git").is_dir()
    muse = clone("muse2api", "https://github.com/www222fff/muse2api", MUSE_COMMIT)
    if fresh:
        run("git", "apply", VENDOR / "muse2api.patch", cwd=muse)
    if not (muse / ".venv").is_dir():
        run("uv", "venv", "--quiet", "--python", "3.12", ".venv", cwd=muse)
    run("uv", "pip", "install", "--quiet", "--python", muse / ".venv" / "Scripts" / "python.exe", "-r", VENDOR / "muse2api-requirements.txt", cwd=muse)
    if not list((VENDOR / "browsers").glob("chromium-*/chrome-win64/chrome.exe")):
        run("uvx", "playwright", "install", "--no-shell", "chromium", PLAYWRIGHT_BROWSERS_PATH=str(VENDOR / "browsers"))
    print("OK: vendor/muse2api, vendor/browsers")


if __name__ == "__main__":
    sys.exit(main())
