"""Job queue. Rules that protect paid credits:
- a job is claimed and marked `submitting` before anything is sent;
- after a crash, a job with an upstream id is asked about again, one without an id becomes `unknown` and is never resent;
- only errors that prove the request was not accepted may be tried again;
- projects take turns: a long list from one project does not hold up the others;
- an account that was refused stays in use, after the others: the owner wants every order tried while credit is left. A job moves to
  another account only when the refusal proves nothing was ordered, and to another source only when the caller left it at auto.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import crypto, media, proc
from .config import OUTPUTS
from .db import DB
from .providers import PROVIDERS, ProviderError

log = logging.getLogger("hub")
FINAL = ("done", "failed", "cancelled", "unknown", "download_failed")
RELEASES_IDEM = ("failed", "cancelled")  # the same Idempotency-Key may be used again after these
MAX_ATTEMPTS = 5
POLL_S = 5
POLL_LIMIT_S = 40 * 60


def month_start() -> float:
    return datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


class Engine:
    def __init__(self, db: DB):
        self.db, self.claim, self.stop_event = db, threading.RLock(), threading.Event()
        self.wake = threading.Event()
        self.threads: dict[str, threading.Thread] = {}

    # ------------------------------------------------------------ accounts
    def account(self, row: dict) -> dict:
        """Row with its secret opened, only for handing to a provider."""
        secret = crypto.unseal(row["secret"]) if row["secret"] else None
        if not secret and row["secret_env"]:
            from path_guard import env_value
            secret = env_value(row["secret_env"]) or None
        return {"id": row["id"], "config": json.loads(row["config"]), "secret": secret}

    def used(self, column: str, value: str) -> int:
        return self.db.one(f"SELECT COUNT(*) n FROM jobs WHERE {column}=? AND kind IN ('video','image') AND created>=? "
                           "AND status NOT IN ('failed','cancelled')", value, month_start())["n"]

    def busy(self, account_id: str) -> int:
        return self.db.one("SELECT COUNT(*) n FROM jobs WHERE account_id=? AND status IN ('submitting','running')",
                           account_id)["n"]

    def candidates(self, provider: str, kind: str, params: dict, tried: list[str]) -> tuple[list[dict], str]:
        """Usable accounts in priority order, and why there are none."""
        # Within the order the user set, accounts take turns; one that failed three times in the last day goes after the others.
        rows = self.db.all("""SELECT a.* FROM accounts a WHERE (?='auto' OR provider=?) ORDER BY paused IS NOT NULL, priority,
            (SELECT COUNT(*) FROM jobs WHERE account_id=a.id AND status='failed' AND created>?) >= 3,
            (SELECT COALESCE(MAX(started), 0) FROM jobs WHERE account_id=a.id), created""", provider, provider, time.time() - 86400)
        good, why = [], "Chưa có tài khoản nào cho nguồn này" if not rows else ""
        for a in rows:
            prov = PROVIDERS.get(a["provider"])
            if prov is None or kind not in prov.kinds or a["id"] in tried:
                continue
            if not a["enabled"]:
                why = why or f"{a['label']} đang tắt"
                continue
            if a["monthly_limit"] and self.used("account_id", a["id"]) >= a["monthly_limit"]:
                why = f"{a['label']} đã hết hạn mức tháng"
                continue
            try:
                prov.validate(kind, params, params.get("n_images", 0))
            except ValueError as e:
                why = str(e)
                continue
            good.append(a)
        return good, why or "Không có tài khoản phù hợp"

    def at_once(self, row: dict, kind: str) -> int:
        """How many jobs of this kind may run together on one account row."""
        return min(row["max_concurrency"], PROVIDERS[row["provider"]].slots(kind) or row["max_concurrency"])

    def has_room(self, row: dict, kind: str) -> bool:
        going = self.db.all("SELECT kind FROM jobs WHERE account_id=? AND status IN ('submitting','running')", row["id"])
        # Images and videos share the accounts of a source, though some of these can make only one of the two.
        return (len(going) < max(self.at_once(row, k) for k in PROVIDERS[row["provider"]].kinds)
                and sum(g["kind"] == kind for g in going) < self.at_once(row, kind))

    def queue(self) -> list[dict]:
        """Queued jobs in the order they will start: the project with the fewest jobs going comes first, then the one served longest ago."""
        project = "COALESCE(json_extract(params, '$.project'), '')"
        going = Counter(r["p"] for r in self.db.all(f"SELECT {project} p FROM jobs WHERE status IN ('submitting','running')"))
        served = {r["p"]: r["t"] or 0 for r in self.db.all(f"SELECT {project} p, MAX(started) t FROM jobs WHERE created>? GROUP BY p",
                                                       time.time() - 86400)}
        keyed = []
        for i, j in enumerate(self.db.all(f"SELECT *, {project} p FROM jobs WHERE status='queued' ORDER BY created, rowid")):
            p = j.pop("p")
            keyed.append(((going[p], served.get(p, 0), i), j))
            going[p] += 1
        return [j for _, j in sorted(keyed, key=lambda x: x[0])]

    # ------------------------------------------------------------ loop
    def start(self) -> None:
        self.recover()
        threading.Thread(target=self._loop, name="scheduler", daemon=True).start()

    def recover(self) -> None:
        for j in self.db.all("SELECT * FROM jobs WHERE status IN ('submitting','running','downloading')"):
            if j["upstream_id"]:
                self._spawn(j["id"], self._follow)
            else:
                self.finish(j["id"], "unknown", "unknown_submit",
                            "Hub dừng khi đang gửi, không biết nguồn đã nhận chưa. Không tự gửi lại để tránh mất lượt hai lần.")

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the scheduler must survive any single bad job
                log.exception("scheduler")
            self.wake.wait(1.0)
            self.wake.clear()

    def refresh_muse(self) -> None:
        for a in self.db.all("SELECT * FROM accounts WHERE provider='muse2api' AND enabled=1"):
            PROVIDERS["muse2api"].refresh(self.account(a))

    def tick(self) -> None:
        if self.db.one("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1"):
            self.refresh_muse()
        with self.claim:
            for j in self.queue():
                if j["not_before"] > time.time():
                    continue
                params, tried = json.loads(j["params"]), json.loads(j["tried"])
                rows, why = self.candidates(j["provider"], j["kind"], params, tried)
                if not rows:
                    self.finish(j["id"], "failed", j["error_code"] or "no_account", j["error"] or why)
                    continue
                free = next((a for a in rows if self.has_room(a, j["kind"])), None)
                if free:
                    self.db.update("jobs", j["id"], status="submitting", account_id=free["id"], started=time.time())
                    self._spawn(j["id"], self._submit)

    def _spawn(self, job_id: str, fn) -> None:
        def body():
            try:
                fn(self.job(job_id))
            except Exception as e:  # noqa: BLE001
                log.exception("job %s", job_id)
                j = self.job(job_id)
                if j and j["status"] not in FINAL:
                    self.finish(job_id, "unknown", "internal", f"Lỗi trong hub: {type(e).__name__}")
            finally:
                self.threads.pop(job_id, None)
                self.wake.set()
        t = threading.Thread(target=body, name=job_id, daemon=True)
        self.threads[job_id] = t
        t.start()

    def job(self, job_id: str) -> dict:
        return self.db.one("SELECT * FROM jobs WHERE id=?", job_id)

    def finish(self, job_id: str, status: str, code: str | None = None, error: str | None = None, **fields) -> None:
        self.db.update("jobs", job_id, status=status, error_code=code, error=error, finished=time.time(), **fields)

    # ------------------------------------------------------------ provider jobs
    def _parts(self, j: dict):
        row = self.db.one("SELECT * FROM accounts WHERE id=?", j["account_id"])
        if row is None:
            raise ProviderError("account_deleted", "Tài khoản đã bị xoá khi job đang chạy")
        prov, params = PROVIDERS[row["provider"]], json.loads(j["params"])
        p = {"prompt": params["prompt"], **prov.validate(j["kind"], params, params.get("n_images", 0))}
        job_dir = OUTPUTS / j["id"]
        return prov, self.account(row), row, p, sorted((job_dir / "in").glob("*")), job_dir

    def _submit(self, j: dict) -> None:
        row = None
        try:
            prov, acc, row, p, images, job_dir = self._parts(j)
            if prov.blocking:
                raw = job_dir / ("raw.mp4" if j["kind"] == "video" else "raw.png")
                meta = prov.run(acc, j["id"], j["kind"], p, images, job_dir, raw)
                self.db.update("jobs", j["id"], status="downloading", upstream_id=meta.get("media_id") or meta.get("media_name"))
                return self._store(self.job(j["id"]), raw, p, images, {}, meta)
            uid = prov.submit(acc, j["kind"], p, images)
        except proc.Stopped:
            return self.finish(j["id"], "unknown", "stopped", "Đã dừng gflow. Nếu Flow đã nhận lệnh, clip vẫn có thể nằm trong Flow.")
        except ProviderError as e:
            return self._submit_failed(j, row, e)
        self.db.update("jobs", j["id"], status="running", upstream_id=uid)
        if row["paused"]:
            self.db.update("accounts", row["id"], paused=None)  # it took an order again
        self._follow(self.job(j["id"]))

    def _submit_failed(self, j: dict, row: dict | None, e: ProviderError) -> None:
        if e.pause and row:
            self.db.update("accounts", row["id"], paused=e.message)
        if e.sent:
            return self.finish(j["id"], "unknown", e.code, e.message)
        if row:  # nothing was ordered: another account may take it
            tried = json.loads(j["tried"]) + [row["id"]]
            if self.candidates(j["provider"], j["kind"], json.loads(j["params"]), tried)[0]:
                return self.db.update("jobs", j["id"], status="queued", account_id=None, attempts=0, tried=tried,
                                      error_code=e.code, error=e.message)
        if e.retry and j["attempts"] + 1 < MAX_ATTEMPTS:
            wait = 10 * 2 ** j["attempts"]
            return self.db.update("jobs", j["id"], status="queued", account_id=None, attempts=j["attempts"] + 1,
                                  not_before=time.time() + wait, error_code=e.code, error=e.message)
        self.finish(j["id"], "failed", e.code, e.message)

    def _follow(self, j: dict) -> None:
        """Ask about an accepted job until it ends. Never submits."""
        try:
            prov, acc, _row, p, images, job_dir = self._parts(j)
        except ProviderError as e:
            return self.finish(j["id"], "unknown", e.code, e.message)
        ext, echo = (".mp4" if j["kind"] == "video" else ".img"), {}
        media_ref, t0 = j["media"], time.time()
        while not media_ref:
            if self.stop_event.is_set():
                return
            try:
                r = prov.poll(acc, j["kind"], j["upstream_id"])
            except ProviderError as e:
                r = {"status": "running"} if not e.pause else {"status": "lost", "code": e.code, "error": e.message}
            if r["status"] == "done":
                if not r.get("media"):
                    return self.finish(j["id"], "download_failed", "no_media", "Nguồn báo xong nhưng không trả file")
                media_ref, echo = r["media"], r.get("echo") or {}
                self.db.update("jobs", j["id"], status="downloading", media=media_ref)
            elif r["status"] == "failed":
                if r.get("code") != "cancelled":
                    return self.finish(j["id"], "failed", r.get("code"), r.get("error"))
                asked = self.job(j["id"])["error_code"] == "cancel_requested"
                return self.finish(j["id"], "cancelled" if asked else "unknown", "cancelled",
                                   "Đã huỷ" if asked else "Nguồn tự dừng job này; clip có thể đã được tạo")
            elif r["status"] == "lost" or time.time() - t0 > POLL_LIMIT_S:
                return self.finish(j["id"], "unknown", r.get("code") or "timeout",
                                   r.get("error") or "Quá lâu chưa xong. Bấm Hỏi lại để kiểm tra tiếp, không mất thêm lượt.")
            else:
                self.stop_event.wait(POLL_S)
        raw = job_dir / f"raw{ext}"
        for attempt in range(4):
            try:
                prov.fetch(acc, media_ref, raw)
                break
            except Exception as e:  # noqa: BLE001 - paid result: keep the link and allow another download
                err = e.message if isinstance(e, ProviderError) else type(e).__name__
                if attempt == 3 or self.stop_event.wait(3 * 2 ** attempt):
                    return self.finish(j["id"], "download_failed", "download", f"Clip đã tạo nhưng tải về lỗi: {err}")
        self._store(j, raw, p, images, echo, {})

    def _store_raw(self, j: dict) -> None:
        _prov, _acc, _row, p, images, job_dir = self._parts(j)
        self._store(j, next(job_dir.glob("raw.*")), p, images, {}, {})

    def _store(self, j: dict, raw: Path, p: dict, images: list[Path], echo: dict, meta: dict) -> None:
        out = raw.with_name("video.mp4" if j["kind"] == "video" else "image.png")
        try:
            if j["kind"] == "image":
                meta |= media.finish_image(raw, out)
                raw.unlink()
            else:
                meta |= media.probe_video(raw)
                wrong = [k for k, want in (("aspect_ratio", p["aspect_ratio"]), ("duration_seconds", p.get("duration")))
                         if echo.get(k) not in (None, want)]
                said = " ".join(str(echo.get("prompt") or "").split()).rstrip(".…")
                if not " ".join(p["prompt"].split()).startswith(said):  # tolerate reflowed or shortened echoes
                    wrong.append("prompt")
                if len(images) == 1:
                    meta["start_match"] = media.start_match(raw, meta, images[0])
                    if meta["start_match"] is not None and meta["start_match"] < media.START_MATCH_MIN:
                        wrong.append("khung hình đầu")
                if wrong and echo:  # only KVAPI is known to attach another job's video to our id
                    return self.finish(j["id"], "failed", "mismatch", f"Nguồn trả nhầm clip (lệch: {', '.join(wrong)})", result=meta)
                os.replace(raw, out)
        except Exception as e:  # noqa: BLE001
            return self.finish(j["id"], "download_failed", "bad_file", f"File kết quả không đọc được: {e}")
        self._done(j, out, meta)

    def _done(self, j: dict, out: Path | None, meta: dict) -> None:
        save_to = json.loads(j["params"]).get("save_to")
        if save_to and out:
            try:
                dest = Path(save_to)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with out.open("rb") as src, dest.open("xb") as dst:  # "x": never overwrite somebody's file
                    shutil.copyfileobj(src, dst)
                if dest.stat().st_size != out.stat().st_size:
                    raise OSError("short copy")
                meta["saved_to"] = str(dest)
                out = dest
                shutil.rmtree(OUTPUTS / j["id"], ignore_errors=True)  # delivered: the hub keeps no second copy
            except OSError as e:
                meta["save_error"] = f"Không chép được sang {save_to}: {type(e).__name__}"
        self.finish(j["id"], "done", output=str(out) if out else None, result=meta)

    # ------------------------------------------------------------ user actions
    def cancel(self, job_id: str) -> tuple[bool, str]:
        with self.claim:
            j = self.job(job_id)
            if j["status"] == "queued":
                self.finish(job_id, "cancelled", "cancelled", "Đã huỷ trước khi gửi")
                return True, "Đã huỷ, chưa mất lượt"
        if j["status"] in FINAL:
            return False, "Job đã kết thúc"
        row = self.db.one("SELECT * FROM accounts WHERE id=?", j["account_id"])
        if j["status"] == "running" and row and PROVIDERS[row["provider"]].can_cancel:
            try:
                self.db.update("jobs", job_id, error_code="cancel_requested")
                PROVIDERS[row["provider"]].cancel(self.account(row), j["upstream_id"])
                return True, "Đã gửi lệnh huỷ. Lượt của nguồn có thể vẫn bị tính."
            except ProviderError as e:
                return False, e.message
        return False, "Đã gửi cho nguồn và nguồn này không hỗ trợ huỷ"

    def recheck(self, job_id: str) -> tuple[bool, str]:
        """Ask again about, or download again, a job the source already accepted. Never submits."""
        with self.claim:
            j = self.job(job_id)
            if j["status"] not in ("unknown", "download_failed") or not j["upstream_id"]:
                return False, "Chỉ hỏi lại được job đã có mã của nguồn"
            row = self.db.one("SELECT * FROM accounts WHERE id=?", j["account_id"])
            if row is None or PROVIDERS[row["provider"]].blocking:
                return False, "Nguồn này không cho hỏi lại; mở Flow để xem clip"
            # A stored link may have expired, so ask for a fresh one.
            self.db.update("jobs", job_id, status="running", media=None, error=None, error_code=None, finished=None)
        self._spawn(job_id, self._follow)
        return True, "Đang hỏi lại nguồn"

    def allow_resend(self, job_id: str) -> tuple[bool, str]:
        """A person looked at the source and decided: the same request (same Idempotency-Key) may be sent as a new job."""
        with self.claim:
            if self.job(job_id)["status"] != "unknown":
                return False, "Chỉ dùng cho job chưa rõ kết quả"
            self.finish(job_id, "failed", "released", "Bạn đã kiểm tra và cho phép tạo lại", idem=None)
        return True, "Đã cho phép. Gửi lại yêu cầu để tạo clip mới."
