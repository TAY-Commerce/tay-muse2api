"""Shared path guard for every CLI that sends files to Gemini or ChatGPT.

Rules:
- the run dir must resolve under <project>/outputs/;
- every path argument must resolve (realpath, case-insensitive) inside the run dir;
- some names are always refused, even inside the run dir.

Violations raise PathRejected; callers exit with code 17.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
VENDOR_DIR = PROJECT_ROOT / "vendor"
EXIT_PATH = 17

DENY_PARTS = ("secrets", ".env", "cookie", "review-assets", "reviews.md", ".state", "config.json")


class PathRejected(Exception):
    pass


def _real(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def load_env(path: Path | None = None) -> dict[str, str]:
    """Parse KEY=VALUE lines from the project env file. Values are never printed."""
    path = path or PROJECT_ROOT / ".env"
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def env_value(name: str, default: str = "") -> str:
    return os.environ.get(name) or load_env().get(name) or default


def _inside(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:  # different drives
        return False


def check_run_dir(run_dir: str | Path) -> Path:
    real = _real(run_dir)
    if not _inside(real, _real(OUTPUTS_DIR)) or real == _real(OUTPUTS_DIR):
        raise PathRejected(f"run dir must be inside outputs/: {run_dir}")
    return Path(os.path.realpath(str(run_dir)))


def check_path(path: str | Path, run_dir: str | Path) -> Path:
    real = _real(path)
    run_real = _real(check_run_dir(run_dir))
    lowered = real.replace("\\", "/").lower()
    for part in DENY_PARTS:
        if part in lowered:
            raise PathRejected(f"path contains a forbidden name ({part}): {Path(path).name}")
    if _inside(real, _real(VENDOR_DIR)):
        raise PathRejected("path is inside the engines folder (vendor/)")
    if not _inside(real, run_real):
        raise PathRejected(f"path is outside the run dir: {Path(path).name}")
    return Path(os.path.realpath(str(path)))
