"""Contract every video/image source implements, plus safe HTTP download shared by them."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

MAX_DOWNLOAD = 500 * 1024 * 1024
transport: httpx.BaseTransport | None = None  # tests plug a MockTransport in here


def http(timeout: float = 60.0) -> httpx.Client:
    return httpx.Client(timeout=timeout, transport=transport, trust_env=False, follow_redirects=False,
                        headers={"User-Agent": "video-hub/1.0"})


class ProviderError(Exception):
    """sent=False: the request certainly was not accepted, so nothing was charged and it may be tried again.
    pause=True: the account needs a person (bad key, no credit, a warning): shown in the web UI, and other accounts go first."""

    def __init__(self, code: str, message: str, *, sent: bool = True, pause: bool = False, retry: bool = False):
        super().__init__(message)
        self.code, self.message = code, redact(message)[:400]
        self.sent, self.pause, self.retry = sent, pause, retry


def redact(text: str) -> str:
    text = re.sub(r"(?i)bearer\s+\S+", "Bearer [ẩn]", str(text))
    return re.sub(r"[A-Za-z0-9_\-+/=.]{40,}", "[ẩn]", text)


class Provider:
    name = ""
    public = ""  # what callers write and read as `provider`
    label = ""
    kinds: tuple[str, ...] = ()
    blocking = False  # True: run() does the whole job in one call and has no id to ask about later
    can_cancel = False
    secret_env_allowed: tuple[str, ...] = ()
    fields: list[dict] = []  # what the account form asks for
    models: dict[str, list[str]] = {}

    def clean_config(self, config: dict) -> dict:
        return {}

    def validate(self, kind: str, p: dict, n_images: int) -> dict:
        """Return normalised params or raise ValueError with a message for the caller."""
        raise NotImplementedError

    def check(self, acc: dict) -> dict:
        raise NotImplementedError

    def submit(self, acc: dict, kind: str, p: dict, images: list[Path]) -> str:
        raise NotImplementedError

    def poll(self, acc: dict, kind: str, upstream_id: str) -> dict:
        """{'status': 'running'|'done'|'failed'|'lost', 'media': str, 'echo': dict, 'code': str, 'error': str}"""
        raise NotImplementedError

    def fetch(self, acc: dict, media: str, dest: Path) -> None:
        raise NotImplementedError

    def cancel(self, acc: dict, upstream_id: str) -> bool:
        return False

    # accounts living inside a gateway (muse2api); None = this source has none
    def slots(self, kind: str) -> int | None:
        """How many jobs of this kind the source can work on at once; None = only the limit the user set counts."""
        return None

    def sub_list(self, acc: dict) -> dict | None:
        return None


def pick(value, allowed, what: str, default=None):
    value = default if value in (None, "") else value
    if value not in allowed:
        raise ValueError(f"{what} phải là một trong: {', '.join(map(str, allowed))}")
    return value


def public_https(url: str) -> None:
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname or u.username:
        raise ProviderError("bad_media_url", "Link kết quả không phải https")
    if transport is not None:
        return
    for info in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ProviderError("bad_media_url", "Link kết quả trỏ vào mạng nội bộ")


def download(url: str, dest: Path, check=public_https, headers: dict | None = None) -> None:
    """Stream to <dest>.part, then rename. `check` runs on the URL and on every redirect."""
    part = dest.with_name(dest.name + ".part")
    with http(300) as c:
        for _ in range(4):
            check(url)
            with c.stream("GET", url, headers=headers) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["location"])
                    continue
                if r.status_code != 200:
                    raise ProviderError("download_http", f"Tải kết quả lỗi HTTP {r.status_code}")
                size = 0
                with part.open("wb") as fh:
                    for chunk in r.iter_bytes(1 << 20):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise ProviderError("too_large", "File kết quả quá lớn")
                        fh.write(chunk)
                os.replace(part, dest)
                return
    raise ProviderError("download_http", "Quá nhiều lần chuyển hướng khi tải kết quả")
