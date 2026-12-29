"""Account secrets at rest: Windows DPAPI, so data/hub.db is useless on another PC or Windows user."""
from __future__ import annotations

import win32crypt

_ENTROPY = b"video-hub/v1"


def seal(plain: str) -> bytes:
    return win32crypt.CryptProtectData(plain.encode("utf-8"), "video-hub", _ENTROPY, None, None, 0)


def unseal(blob: bytes) -> str:
    return win32crypt.CryptUnprotectData(blob, _ENTROPY, None, None, 0)[1].decode("utf-8")
