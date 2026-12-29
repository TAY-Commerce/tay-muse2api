"""The muse2api gateway (vendor/muse2api) as a child of the hub: started when first needed, gone when the hub closes.

It keeps the muse.ai accounts in data/muse2api and drives muse.ai with its own Chromium. Only the hub can call it: the key is
made anew at each start and never leaves this process.
"""
from __future__ import annotations

import json
import secrets
import subprocess
import threading
import time

import httpx

from . import proc, proxy_relay
from .config import DATA, HOST, PORT, REPO

HOME = REPO / "vendor" / "muse2api"
PYTHON = HOME / ".venv" / "Scripts" / "python.exe"
DATA_DIR = DATA / "muse2api"
LOG = DATA_DIR / "gateway.log"
BASE = f"http://{HOST}:{PORT + 10}"
KEY = "m2a-" + secrets.token_urlsafe(32)
START_TIMEOUT_S = 60

_lock = threading.Lock()
_proc: subprocess.Popen | None = None


class GatewayError(Exception):
    pass


def _env(chrome) -> dict:
    settings = {
        "DRIVER": "browser", "HOST": HOST, "PORT": PORT + 10, "CDP_PORT": PORT + 11, "DATA_DIR": DATA_DIR, "CHROMIUM_PATH": chrome,
        "API_KEY": KEY, "ADMIN_KEY": KEY,
        "MAX_FAILOVER": 20,  # only after muse.ai said the account cannot make it (our patch): nothing was ordered twice
        "ACCOUNT_MAX_CONCURRENCY": 1, "WARM_THREADS": 0,
        "POOL_STRATEGY": "fair",  # accounts take turns, weak ones less often; one that keeps failing rests (our patch)
        "POOL_ACQUIRE_TIMEOUT": 1800,  # wait for a busy account; the hub stops asking after 40 minutes
        "VIDEO_TIMEOUT": 900, "MEDIA_RETENTION_DAYS": 3}
    # Chromium and the gateway's own calls both leave through the relay, which holds the proxy.
    return proc.small_env(PYTHONPATH=str(HOME / "src"), MUSE2API_BROWSER_PROXY=proxy_relay.URL, HTTP_PROXY=proxy_relay.URL,
                          HTTPS_PROXY=proxy_relay.URL, NO_PROXY="127.0.0.1,localhost", **{f"MUSE2API_{k}": str(v) for k, v in settings.items()})


def worth_starting() -> bool:
    """False while there is no muse.ai account: the gateway's Chromium takes about 650 MB, so it stays off until one is added."""
    if _proc is not None:
        return True
    try:
        return bool(json.loads((DATA_DIR / "accounts.json").read_text(encoding="utf-8")))
    except FileNotFoundError:
        return False
    except ValueError:
        return True  # let the gateway itself report a damaged file


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def ensure() -> None:
    """Return when the gateway answers; start it first if it is not running."""
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            return
        chrome = next((REPO / "vendor" / "browsers").glob("chromium-*/chrome-win64/chrome.exe"), None)
        if chrome is None or not PYTHON.is_file():
            raise GatewayError("Chưa cài gateway Muse: chạy .venv\\Scripts\\python scripts\\setup-engines.py")
        try:
            proxy_relay.start()
        except OSError as e:
            raise GatewayError(str(e)) from e
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if LOG.is_file() and LOG.stat().st_size > 5_000_000:
            LOG.replace(LOG.with_suffix(".old.log"))
        with LOG.open("ab") as log:
            p = subprocess.Popen([str(PYTHON), "-m", "muse2api"], cwd=DATA_DIR, env=_env(chrome), stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, creationflags=proc.NO_WINDOW)
        end = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < end and p.poll() is None:
            try:
                if httpx.get(f"{BASE}/healthz", timeout=2, trust_env=False).status_code == 200 and p.poll() is None:
                    _proc = p
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.3)
        proc.kill_tree(p.pid)
        raise GatewayError("Gateway Muse không khởi động được, xem data/muse2api/gateway.log")


def stop() -> None:
    global _proc
    with _lock:
        if _proc is not None:
            proc.kill_tree(_proc.pid)
            _proc = None
