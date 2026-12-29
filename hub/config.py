"""Paths and fixed settings of the hub. Everything the hub writes lives under data/ (git-ignored)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))  # path_guard, reused by the scripts and the hub

HOST = "127.0.0.1"  # loopback only: programs on this PC call without a key
PORT = int(os.environ.get("VIDEO_HUB_PORT", "27900"))
DATA = Path(os.environ.get("VIDEO_HUB_DATA", REPO / "data")).resolve()
DB_PATH = DATA / "hub.db"
OUTPUTS = DATA / "outputs"
STATIC = Path(__file__).resolve().parent / "static"

ASPECTS_VIDEO = ("9:16", "16:9")
ASPECTS_IMAGE = ("9:16", "16:9", "1:1", "3:4", "4:3")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 5
MAX_BODY_BYTES = 64 * 1024 * 1024
MAX_WAIT_S = 50  # MCP clients often give up after 60 s


def venv_python(name: str) -> Path:
    return REPO / name / "Scripts" / "python.exe"
