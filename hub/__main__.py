"""python -m hub          start Video Hub in the background if needed, then open the web UI, already signed in
python -m hub stop     stop it
python -m hub serve    run it in this window (for debugging)"""
from __future__ import annotations

import subprocess
import sys
import time
import webbrowser

import httpx

from . import VERSION
from .config import DATA, HOST, PORT, REPO

URL = f"http://{HOST}:{PORT}"


def serve() -> int:
    import logging
    from logging.handlers import RotatingFileHandler

    import uvicorn

    from . import proc
    from .api import create_app
    from .service import Service, single_instance
    lock = single_instance()  # kept open until the process ends
    handler = RotatingFileHandler(DATA / "hub.log", maxBytes=5_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s %(message)s")
    proc.bind_children_to_this_process()
    app = create_app(Service())
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, access_log=False, log_config=None, timeout_graceful_shutdown=3))
    app.state.shutdown = lambda: setattr(server, "should_exit", True)
    print(f"Video Hub: {URL}  (Ctrl+C để dừng)", flush=True)
    server.run()
    lock.close()
    return 0


def running_version() -> str | None:
    try:
        h = httpx.get(f"{URL}/health", timeout=2, trust_env=False).json()
        return h["version"] if h.get("service") == "video-hub" else None
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def start_hidden() -> None:
    """No window, and not tied to the terminal it was started from: closing that terminal leaves the hub running."""
    from .proc import BREAKAWAY, NO_WINDOW
    cmd = [sys.executable, "-m", "hub", "serve"]
    quiet = dict(cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    group = subprocess.CREATE_NEW_PROCESS_GROUP  # Ctrl+C in the terminal must not reach it
    try:
        subprocess.Popen(cmd, creationflags=NO_WINDOW | group | BREAKAWAY, **quiet)
    except OSError:  # the terminal's job forbids breaking away
        subprocess.Popen(cmd, creationflags=NO_WINDOW | group, **quiet)


def open_ui() -> int:
    version = running_version()
    if version is None:
        start_hidden()
        end = time.monotonic() + 30
        while version is None and time.monotonic() < end:
            time.sleep(0.3)
            version = running_version()
    if version is None:
        print(f"Muse Hub chưa chạy được ở {URL}. Xem {DATA / 'hub.log'}")
        return 1
    if version != VERSION:
        print(f"Bản cũ ({version}) vẫn đang chạy. Tắt nó (đóng cửa sổ \"Muse Hub\" hoặc chạy run-hub.bat stop) rồi chạy lại.")
        return 1
    webbrowser.open(URL)
    print(f"Đã mở {URL} (hub chạy ẩn; tắt bằng: run-hub.bat stop)")
    return 0


def stop() -> int:
    from .service import single_instance
    if running_version() is None:
        print("Muse Hub không chạy.")
        return 0
    with httpx.Client(timeout=10, trust_env=False) as c:
        r = c.post(f"{URL}/admin/shutdown", headers={"X-Hub-UI": "1"})
    end = time.monotonic() + 20
    while r.is_success and time.monotonic() < end:
        try:
            single_instance().close()  # free only once the old process is gone, so a restart right after this works
            print("Đã tắt Video Hub.")
            return 0
        except SystemExit:
            pass
        time.sleep(0.3)
    print("Chưa tắt được. Nếu là bản cũ, đóng cửa sổ \"Video Hub\".")
    return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    commands = {"open": open_ui, "stop": stop, "serve": serve}
    cmd = sys.argv[1] if len(sys.argv) > 1 else "open"
    if cmd not in commands:
        raise SystemExit(__doc__)
    sys.exit(commands[cmd]())
