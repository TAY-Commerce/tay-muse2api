"""What REST, MCP and the web UI all call."""
from __future__ import annotations

import hashlib
import heapq
import hmac
import json
import msvcrt
import re
import secrets
import shutil
import time
import uuid
from pathlib import Path

from . import crypto, media, muse_gateway, outside, proxy_relay
from .config import DATA, DB_PATH, MAX_IMAGES, OUTPUTS, REPO
from .db import DB
from .engine import FINAL, RELEASES_IDEM, Engine
from .providers import PROVIDERS, ProviderError

UI = {"id": "ui", "root_dir": None}
# Projects read images from and write new results to the user's own folders, never system ones.
LOCAL = {"id": "local", "root_dir": str(Path.home())}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def single_instance():
    """Hold an OS lock before touching the database, so a second launch cannot 'recover' the first one's live jobs."""
    DATA.mkdir(parents=True, exist_ok=True)
    fh = (DATA / "hub.lock").open("a+b")
    fh.seek(0)
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit("Video Hub đang chạy rồi.") from None
    return fh


def admin_token() -> str:
    f = DATA / "admin-token"
    if not f.is_file():
        DATA.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_urlsafe(32), encoding="ascii")
    return f.read_text(encoding="ascii").strip()


def project_of(save_to: str | None) -> str:
    """The project folder a result goes to, so that projects can take turns: the git folder around it, else the first folders under home."""
    if not save_to:
        return ""
    folder, home = Path(save_to).parent, Path.home()
    for p in (folder, *folder.parents):
        if p == home:
            break
        if (p / ".git").exists():
            return str(p)
    return str(home.joinpath(*folder.relative_to(home).parts[:2])) if folder.is_relative_to(home) else str(folder)


def public(provider: str) -> str:
    return PROVIDERS[provider].public if provider in PROVIDERS else provider


class Service:
    def __init__(self, db: DB | None = None):
        self.db = db or DB(DB_PATH)
        self.engine = Engine(self.db)
        OUTPUTS.mkdir(parents=True, exist_ok=True)
        self._own_muse_row()
        proxy_relay.upstream = self._muse_proxy

    def _own_muse_row(self) -> None:
        """Muse is always there as one row. A row that points at a gateway outside this repo is taken over, after a backup."""
        old = self.db.one("SELECT * FROM accounts WHERE provider='muse2api' ORDER BY created LIMIT 1")
        if old is None:
            self.db.insert("accounts", {"id": "acc_muse", "provider": "muse2api", "label": "Muse", "priority": 5, "max_concurrency": 4,
                                        "created": time.time()})
        elif old["config"] != "{}":
            self.db.backup(DATA / "hub.before-own-gateway.db")
            self.db.run("DELETE FROM accounts WHERE provider='muse2api' AND id<>?", old["id"])
            self.db.update("accounts", old["id"], label="Muse", config="{}", secret=None, secret_tail=None, paused=None,
                           last_status=None, last_check=None)

    def _muse_proxy(self) -> str | None:
        row = self.db.one("SELECT * FROM accounts WHERE provider='muse2api'")
        return self.engine.account(row)["secret"] if row else None

    # ------------------------------------------------------------ caller
    @staticmethod
    def caller() -> dict:
        """Any program on this PC, without a key."""
        return LOCAL

    # ------------------------------------------------------------ jobs
    def create(self, who: dict, kind: str, body: dict, idem: str | None = None) -> dict:
        idem_hash = hashlib.sha256(json.dumps([kind, {k: v for k, v in body.items() if k != "provider"}], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if idem and len(idem) > 200:
            raise ApiError(422, "Idempotency-Key tối đa 200 ký tự")
        # provider is left out above: asking again through another source must join the clip already ordered, not buy a second.
        with self.engine.claim:  # idempotency and insert are one step
            if idem and (old := self.db.one("SELECT * FROM jobs WHERE key_id=? AND idem=?", who["id"], idem)):
                if old["idem_hash"] != idem_hash:
                    raise ApiError(409, "Idempotency-Key này đã dùng cho yêu cầu khác")
                if old["status"] not in RELEASES_IDEM:
                    return self.show(old)
                self.db.update("jobs", old["id"], idem=None)
            job_id = "job_" + uuid.uuid4().hex[:16]
            job_dir = OUTPUTS / job_id
            try:
                provider, params = self._prepare(who, kind, body, job_dir)
            except ValueError as e:
                shutil.rmtree(job_dir, ignore_errors=True)
                raise ApiError(422, str(e)) from e
            except ApiError:
                shutil.rmtree(job_dir, ignore_errors=True)
                raise
            self.db.insert("jobs", {"id": job_id, "key_id": who["id"], "kind": kind,
                                    "provider": provider, "params": params, "status": "queued", "idem": idem,
                                    "idem_hash": idem_hash, "created": time.time()})
        self.engine.wake.set()
        return self.show(self.engine.job(job_id))

    def _prepare(self, who, kind, body, job_dir: Path) -> tuple[str, dict]:
        roots = [Path(who["root_dir"])] if who["root_dir"] else []
        save_to = body.get("save_to")
        if save_to:
            want = {"video": ".mp4", "image": ".png"}.get(kind)
            if want is None or Path(save_to).suffix.lower() != want:
                raise ValueError(f"save_to phải là file {want}")
            dest = media.inside(save_to, roots)
            if dest.exists():
                raise ValueError(f"save_to đã có file, hub không ghi đè: {save_to}")
            save_to = str(dest)
        prompt = str(body.get("prompt") or "").strip()
        if not 1 <= len(prompt) <= 32000:
            raise ValueError("prompt từ 1 đến 32000 ký tự")
        provider = re.sub(r"[\s_-]", "", str(body.get("provider") or "muse").lower())
        provider = {"muse": "muse2api"}.get(provider, provider)
        if provider != "auto" and provider not in PROVIDERS:
            raise ValueError("provider là muse hoặc auto")
        paths, b64 = body.get("image_paths") or [], body.get("images") or []
        if len(paths) + len(b64) > MAX_IMAGES:
            raise ValueError(f"Tối đa {MAX_IMAGES} ảnh")
        (job_dir / "in").mkdir(parents=True, exist_ok=True)
        paths = [str(REPO / "characters" / p.removeprefix(outside.LIBRARY)) if p.startswith(outside.LIBRARY) else p for p in paths]
        readable = roots + [REPO / "characters", OUTPUTS]
        for i, src in enumerate([*paths, *b64]):
            if i < len(paths):
                f = media.inside(src, readable)
                if not f.is_file():
                    raise ValueError(f"Không có ảnh: {src}")
                if f.stat().st_size > 8 * 1024 * 1024:
                    raise ValueError("Mỗi ảnh tối đa 8 MB")
                data = f.read_bytes()
            else:
                data = media.decode_b64(src)
            media.store_image(data, job_dir / "in" / f"{i + 1:02d}")
        params = {"prompt": prompt, "n_images": len(paths) + len(b64), "save_to": save_to, "project": project_of(save_to),
                  **{k: body[k] for k in ("model", "aspect_ratio", "duration", "style") if body.get(k) is not None}}
        rows, why = self.engine.candidates(provider, kind, params, [])
        if not rows:
            raise ApiError(409, why)
        return provider, params

    def find(self, job_id: str) -> dict:
        j = self.engine.job(job_id)
        if not j:
            raise ApiError(404, "Không có job này")
        return j

    def preview(self, job_id: str) -> bytes:
        v = self.view(self.find(job_id))
        if v["kind"] not in ("video", "image") or not v["file"]:
            raise ApiError(409, "Job này chưa có ảnh hoặc clip để xem, hoặc file đã bị chuyển đi")
        return media.preview(Path(v["file"]))

    def view(self, j: dict) -> dict:
        acc = self.db.one("SELECT label, provider FROM accounts WHERE id=?", j["account_id"]) if j["account_id"] else None
        p = json.loads(j["params"])
        return {"id": j["id"], "kind": j["kind"], "status": j["status"], "finished": j["status"] in FINAL,
                "provider": public(acc["provider"] if acc else j["provider"]), "account": acc["label"] if acc else None,
                "params": {k: v for k, v in p.items() if v not in (None, [])},
                "file": j["output"] if j["output"] and Path(j["output"]).is_file() else None,
                "file_url": f"/v1/jobs/{j['id']}/file" if j["output"] else None,
                "progress": self.progress(j), "result": json.loads(j["result"]) if j["result"] else None, "error_code": j["error_code"], "error": j["error"],
                "can_recheck": j["status"] in ("unknown", "download_failed") and bool(j["upstream_id"]),
                "created_at": j["created"], "started_at": j["started"], "finished_at": j["finished"]}

    def usual(self, kind: str) -> float:
        """Seconds a job of this kind takes once started; three of four recent ones were at least this quick."""
        took = sorted(r["s"] for r in self.db.all("SELECT finished-started s FROM jobs WHERE kind=? AND status='done' AND started IS NOT NULL "
                                                  "ORDER BY finished DESC LIMIT 40", kind))
        return max(took[len(took) * 3 // 4], 10) if len(took) >= 5 else {"video": 180, "image": 60}.get(kind, 30)

    def progress(self, j: dict) -> dict | None:
        """Where an unfinished job stands, in words another project's AI cannot mistake for a failure."""
        if j["status"] in FINAL:
            return None
        now, usual = time.time(), self.usual(j["kind"])
        if j["status"] != "queued":
            left = max(usual - (now - (j["started"] or now)), 20)
            late = now - (j["started"] or now) > usual
            return {"phase": "making", "ahead": 0, "eta_seconds": round(left), "note": (
                "Taking longer than usual, which is not an error. " if late else "Being made now. ")
                + "Keep waiting until `finished` is true: Video Hub ends the job by itself if the source stops answering."}
        local = False
        rows = [] if local else self.engine.candidates(j["provider"], j["kind"], json.loads(j["params"]), json.loads(j["tried"]))[0]
        row, places = (rows[0], self.engine.at_once(rows[0], j["kind"])) if rows else (None, 1)
        same = (j["kind"],) if local else ("auto", row["provider"] if row else j["provider"])
        ahead = []
        for q in self.engine.queue():
            if q["id"] == j["id"]:
                break
            if (q["kind"] if local else q["provider"]) in same:
                ahead.append(q)
        going = self.db.all("SELECT kind, started FROM jobs WHERE status IN ('submitting','running') AND "
                            + ("kind=?" if local else "account_id=?"), j["kind"] if local else row["id"] if row else "")
        times = {k: self.usual(k) for k in {x["kind"] for x in [*going, *ahead]}}
        free_in = [max(times[g["kind"]] - (now - (g["started"] or now)), 20) for g in going]
        free_in = sorted(free_in + [0.0] * (places - len(free_in)))[:max(places, 1)]
        for q in ahead:
            heapq.heapreplace(free_in, free_in[0] + times[q["kind"]])
        left = free_in[0] + usual
        return {"phase": "waiting", "ahead": len(ahead), "eta_seconds": round(left), "note": (
            f"Waiting in line, which is not an error: {len(ahead)} job(s) before it, {places} made at the same time, projects take turns. "
            f"Expected to finish in about {max(round(left / 60), 1)} min. Nothing is charged yet. Keep waiting; do not create it again or cancel it.")}

    def jobs(self, status: str | None = None, limit: int = 50, most: int = 200) -> list[dict]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if status:
            sql, args = sql + " AND status=?", [*args, status]
        rows = self.db.all(sql + " ORDER BY created DESC, rowid DESC LIMIT ?", *args, max(1, min(limit, most)))
        return [self.view(j) for j in rows]

    def delete_job(self, job_id: str) -> None:
        with self.engine.claim:
            j = self.engine.job(job_id)
            if not j:
                raise ApiError(404, "Không có job này")
            if j["status"] not in FINAL:
                raise ApiError(409, "Job chưa kết thúc")
            shutil.rmtree(OUTPUTS / job_id, ignore_errors=True)
            # Keep the row: monthly limits are counted from it.
            self.db.update("jobs", job_id, output=None, idem=None)

    # ------------------------------------------------------------ accounts
    def account_view(self, a: dict) -> dict:
        prov = PROVIDERS[a["provider"]]
        return {**{k: a[k] for k in ("id", "provider", "label", "enabled", "priority", "max_concurrency", "monthly_limit",
                                     "paused", "last_check", "last_status", "secret_tail", "secret_env")},
                "enabled": bool(a["enabled"]), "provider_label": prov.label, "config": json.loads(a["config"]),
                "has_secret": bool(a["secret"]), "used_this_month": self.engine.used("account_id", a["id"]),
                "running": self.engine.busy(a["id"]), "has_sub_accounts": a["provider"] == "muse2api",
                "needs_login": False}

    def get_account(self, account_id: str) -> dict:
        a = self.db.one("SELECT * FROM accounts WHERE id=?", account_id)
        if not a:
            raise ApiError(404, "Không có tài khoản này")
        return a

    def account_save(self, account_id: str | None, body: dict) -> dict:
        old = self.get_account(account_id) if account_id else None
        prov = PROVIDERS.get(old["provider"] if old else body.get("provider"))
        if prov is None:
            raise ApiError(422, "Chọn nguồn cho tài khoản")
        if prov.name == "muse2api" and not old:
            raise ApiError(422, "Muse đã có sẵn: thêm tài khoản muse.ai bên trong nó")
        try:
            row = {}
            if "label" in body or not old:
                row["label"] = str(body.get("label") or prov.label).strip()[:80]
            if "config" in body or not old:
                row["config"] = prov.clean_config({**(json.loads(old["config"]) if old else {}), **(body.get("config") or {})})
            for k, lo, hi, default in (("priority", 0, 999, 10), ("max_concurrency", 1, 16, 1), ("monthly_limit", 0, 100000, 0)):
                if k in body or not old:
                    v = int(body.get(k) if body.get(k) not in (None, "") else default)
                    if not lo <= v <= hi:
                        raise ValueError(f"{k} từ {lo} đến {hi}")
                    row[k] = v
            if prov.name == "gflow":
                row["max_concurrency"] = 1  # one browser profile, one job
                email = (row.get("config") or json.loads(old["config"]))["email"]
                for a in self.db.all("SELECT id, config FROM accounts WHERE provider='gflow'"):
                    if a["id"] != account_id and json.loads(a["config"])["email"] == email:
                        raise ValueError("Email này đã có trong danh sách")
            if "enabled" in body:
                row["enabled"] = int(bool(body["enabled"]))
        except (ValueError, TypeError) as e:
            raise ApiError(422, str(e)) from e
        env = body.get("secret_env")
        if env and env not in prov.secret_env_allowed:
            raise ApiError(422, "Không được dùng biến môi trường này")
        if env:
            row["secret_env"] = env
        if body.get("secret"):
            s = str(body["secret"]).strip()
            if prov.name == "muse2api":
                try:
                    s = proxy_relay.clean_many(s)
                except ValueError as e:
                    raise ApiError(422, str(e)) from e
            row |= {"secret": crypto.seal(s), "secret_tail": s[-4:] if len(s) >= 12 and prov.name != "muse2api" else "", "paused": None}
        elif body.get("clear_secret"):
            row |= {"secret": None, "secret_tail": None}
        if prov.name == "kvapi" and not old and not body.get("secret") and not env:
            raise ApiError(422, "Nhập API key KVAPI")
        if body.get("resume"):
            row["paused"] = None
        if old:
            self.db.update("accounts", account_id, **row)
        else:
            account_id = "acc_" + uuid.uuid4().hex[:10]
            self.db.insert("accounts", {"id": account_id, "provider": prov.name, "created": time.time(), **row})
        self.engine.wake.set()
        return self.account_view(self.get_account(account_id))

    def account_delete(self, account_id: str) -> None:
        a = self.get_account(account_id)
        if a["provider"] == "muse2api":
            raise ApiError(422, "Muse là nguồn có sẵn: tắt nó, hoặc xoá tài khoản muse.ai")
        with self.engine.claim:
            if self.db.one("SELECT id FROM jobs WHERE account_id=? AND status IN ('submitting','running','downloading')", account_id):
                raise ApiError(409, "Tài khoản đang chạy job, đợi xong rồi xoá")
            self.db.run("DELETE FROM accounts WHERE id=?", account_id)

    def account_check(self, account_id: str) -> dict:
        a, answered = self.get_account(account_id), True
        try:
            r = PROVIDERS[a["provider"]].check(self.engine.account(a))
        except ProviderError as e:
            r, answered = {"ok": False, "summary": e.message, "detail": {}}, e.pause
        fields = {"last_check": time.time(), "last_status": ("ok: " if r["ok"] else "lỗi: ") + r["summary"]}
        if r["ok"]:
            fields["paused"] = None  # the user looked and the source answers again
        elif answered and a["provider"] != "muse2api":  # its accounts come back by themselves after a rest
            fields["paused"] = r["summary"]  # e.g. no credit left: other accounts go first
        self.db.update("accounts", account_id, **fields)
        self.engine.wake.set()
        return r

    # ------------------------------------------------------------ shared knowledge
    def providers(self) -> list[dict]:
        out = []
        for p in PROVIDERS.values():
            rows = self.db.all("SELECT * FROM accounts WHERE provider=?", p.name)
            ready, total = len([a for a in rows if a["enabled"]]), len(rows)
            if p.name == "muse2api":
                on = ready > 0
                ready, total = (p.counts[0] if on else 0), p.counts[1]
                usable = on and (ready > 0 or (total == 0 and muse_gateway.worth_starting()))  # not counted yet: still starting
            else:
                usable = any(a["enabled"] and not a["paused"] for a in rows)
            out.append({"provider": p.public, "label": p.label, "kinds": p.kinds, "models": p.models, "accounts_ready": ready,
                        "accounts_total": total, "ready": usable, "status": [a["last_status"] for a in rows if a["last_status"]],
                        "queue": {"making": sum(self.engine.busy(a["id"]) for a in rows),
                                  "waiting": self.db.one("SELECT COUNT(*) n FROM jobs WHERE status='queued' AND provider=?", p.name)["n"],
                                  "at_once": {k: sum(self.engine.at_once(a, k) for a in rows if a["enabled"]) for k in p.kinds}}})
        return out

    @staticmethod
    def library() -> dict:
        return {"voices": [], "characters": [], "use": ""}

    @staticmethod
    def guide_list() -> list[dict]:
        return [{"name": name, "about": about} for name, (_f, about) in outside.guide_files().items()]

    @staticmethod
    def guide(name: str) -> str:
        found = outside.guide_files().get(name)
        if found is None:
            raise ApiError(404, "Không có tài liệu này; xem danh sách trước")
        return outside.guide(found[0])

    def show(self, j: dict) -> dict:
        """A job as other projects may see it."""
        return outside.job(self.view(j))


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
