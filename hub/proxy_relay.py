"""127.0.0.1:PORT+12 -> the one proxy every muse.ai account shares, adding the login that Chromium cannot be given.

The proxy is read again for each connection, so changing it in the web UI needs no restart. No proxy saved: connect directly.
A saved proxy that fails gives an error; the relay never falls back to this machine's own IP.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import re
import ssl
import threading
from collections.abc import Callable
from urllib.parse import quote, unquote, urlsplit

import httpx

from .config import HOST, PORT

URL = f"http://{HOST}:{PORT + 12}"
TIMEOUT_S = 20
upstream: Callable[[], str | None] = lambda: None  # set by the service: the saved proxy address, or None
_ready = threading.Event()
_lock = threading.Lock()
_rr_lock = threading.Lock()
_rr_idx = 0
_SCHEMES = ("http", "https", "socks5", "socks5h")
_ERR_FMT = "Proxy phải có dạng https://, http://, socks5://, nordvpn://user:pass@host:port hoặc host:port:user:pass"


def _auth_prefix(user: str | None, password: str | None) -> str:
    return f"{quote(user, safe='')}:{quote(password or '', safe='')}@" if user else ""


def clean(text: str) -> str:
    """http(s)/socks5(h)/nordvpn://user:pass@host:port or [scheme:]host:port[:user:pass] -> normalized URL. Never echoes input."""
    text = text.strip()
    if "://" not in text and (m := re.fullmatch(r"(?:(https?|socks5h?):)?([^:@\s]+):(\d+)(?::([^:\s]+):(\S+))?", text, re.I)):
        scheme, host, port, user, password = m.groups()
        if not scheme:
            if host.lower().endswith(".socks.nordhold.net"):
                scheme = "socks5"
            elif host.lower().endswith(".nordvpn.com") and port == "89":
                scheme = "https"
            else:
                scheme = "http"
        text = f"{scheme.lower()}://{_auth_prefix(user, password)}{host}:{port}"
    try:
        u = urlsplit(text)
        scheme = u.scheme.lower()
        if scheme == "nordvpn" and u.hostname:
            is_socks = u.port == 1080 or u.hostname.lower().endswith(".socks.nordhold.net")
            port = u.port or (1080 if is_socks else 89)
            scheme = "socks5" if is_socks else "https"
            auth = _auth_prefix(unquote(u.username) if u.username else None, unquote(u.password) if u.password else None)
            text = f"{scheme}://{auth}{u.hostname}:{port}"
            u = urlsplit(text)
        port = u.port
        ok = scheme in _SCHEMES and bool(u.hostname) and port is not None and 1 <= port <= 65535 and u.path in ("", "/") and not u.query and not u.fragment
        if ok and scheme in ("socks5", "socks5h") and u.username is not None:
            ok = len(unquote(u.username).encode("utf-8")) <= 255 and len(unquote(u.password or "").encode("utf-8")) <= 255
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(_ERR_FMT)
    return text


def parse_list(text: str | None) -> list[str]:
    """Split multi-line proxy text into a deduplicated list of normalized proxy URLs."""
    out, seen = [], set()
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        cleaned = clean(s)
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def clean_many(text: str) -> str:
    """Validate 1 or more newline-separated proxies and return normalized lines."""
    items = parse_list(text)
    if not items:
        raise ValueError(_ERR_FMT)
    return "\n".join(items)


def _pick_upstream() -> str | None:
    global _rr_idx
    saved = upstream()
    if not saved:
        return None
    lines = [x.strip() for x in saved.splitlines() if x.strip()]
    if not lines:
        return None
    with _rr_lock:
        choice = lines[_rr_idx % len(lines)]
        _rr_idx += 1
    return choice


async def _open_http(u, target: str):
    tls = u.scheme == "https"
    r, w = await asyncio.open_connection(u.hostname, u.port, ssl=ssl.create_default_context() if tls else None,
                                         server_hostname=u.hostname if tls else None)
    try:
        auth = ""
        if u.username:
            login = f"{unquote(u.username)}:{unquote(u.password or '')}"
            auth = f"Proxy-Authorization: Basic {base64.b64encode(login.encode()).decode()}\r\n"
        w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n".encode())
        await w.drain()
        status = (await r.readuntil(b"\r\n\r\n")).split(b" ", 2)[1]
        if status != b"200":
            raise OSError(f"proxy said {status.decode('latin-1')}")
    except BaseException:
        w.close()
        raise
    return r, w


async def _open_socks5(u, host: str, port: int):
    r, w = await asyncio.open_connection(u.hostname, u.port)
    try:
        methods = b"\x05\x02\x00\x02" if u.username is not None else b"\x05\x01\x00"
        w.write(methods)
        await w.drain()
        ver, method = await r.readexactly(2)
        if ver != 0x05:
            raise OSError("socks5 bad version")
        if method == 0x02:
            if u.username is None:
                raise OSError("socks5 auth required")
            user_b, pass_b = unquote(u.username).encode("utf-8"), unquote(u.password or "").encode("utf-8")
            w.write(bytes([0x01, len(user_b)]) + user_b + bytes([len(pass_b)]) + pass_b)
            await w.drain()
            auth_ver, auth_status = await r.readexactly(2)
            if auth_ver != 0x01 or auth_status != 0x00:
                raise OSError("socks5 auth failed")
        elif method != 0x00:
            raise OSError("socks5 unsupported auth")
        try:
            ip = ipaddress.ip_address(host)
            addr = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
        except ValueError:
            host_b = host.encode("idna")
            if len(host_b) > 255:
                raise OSError("socks5 host too long")
            addr = b"\x03" + bytes([len(host_b)]) + host_b
        w.write(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
        await w.drain()
        ver, rep, _, atyp = await r.readexactly(4)
        if ver != 0x05 or rep != 0x00:
            raise OSError(f"socks5 connect failed: {rep}")
        if atyp == 0x01:
            await r.readexactly(6)
        elif atyp == 0x03:
            ln = (await r.readexactly(1))[0]
            await r.readexactly(ln + 2)
        elif atyp == 0x04:
            await r.readexactly(18)
        else:
            raise OSError("socks5 bad atyp")
    except BaseException:
        w.close()
        raise
    return r, w


async def _open(target: str):
    """A connection that ends at target (host:443), through the saved proxy when there is one."""
    host, _, port = target.rpartition(":")
    host = host.strip("[]")
    if port != "443" or not host:
        raise OSError("only https")
    saved = _pick_upstream()
    if not saved:
        return await asyncio.open_connection(host, 443)
    u = urlsplit(saved)
    if u.scheme in ("socks5", "socks5h"):
        return await _open_socks5(u, host, 443)
    return await _open_http(u, target)


async def _pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while chunk := await r.read(65536):
            w.write(chunk)
            await w.drain()
    w.close()


async def _client(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
        method, target, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        try:
            if method != "CONNECT":
                raise OSError("only https")
            up_r, up_w = await asyncio.wait_for(_open(target), TIMEOUT_S)
        except Exception:  # noqa: BLE001 - whatever is wrong with the proxy, the browser gets an error, never a direct line
            w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await w.drain()
            return
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
        await asyncio.gather(_pipe(r, up_w), _pipe(up_r, w))
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        pass
    finally:
        w.close()


def start() -> None:
    """Listen in a background thread; safe to call again."""
    failed: list[Exception] = []

    async def serve():
        try:
            server = await asyncio.start_server(_client, HOST, PORT + 12)
        except OSError as e:
            failed.append(e)
            return
        _ready.set()
        async with server:
            await server.serve_forever()

    with _lock:
        if _ready.is_set():
            return
        t = threading.Thread(target=lambda: asyncio.run(serve()), name="proxy-relay", daemon=True)
        t.start()
        while not _ready.wait(0.05):
            if failed or not t.is_alive():
                raise OSError(f"Cổng {PORT + 12} đang bị chương trình khác giữ")


def country() -> str | None:
    """Country the outside world sees through the relay, or None when nothing gets through."""
    start()
    try:
        with httpx.Client(proxy=URL, timeout=TIMEOUT_S, trust_env=False) as c:
            m = re.search(r"^loc=(\w+)", c.get("https://www.cloudflare.com/cdn-cgi/trace").text, re.M)
        return m[1] if m else "?"
    except httpx.HTTPError:
        return None


def countries() -> list[str | None]:
    """Check every configured proxy in order (used by account_check)."""
    saved = upstream()
    lines = [x.strip() for x in (saved or "").splitlines() if x.strip()]
    if not lines:
        return [country()]
    return [country() for _ in lines]
