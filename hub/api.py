"""HTTP app: /v1 for other projects, /mcp for agents (both open to programs on this PC), /admin for the web UI (cookie)."""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import VERSION, muse_gateway, outside
from .config import MAX_BODY_BYTES, MAX_WAIT_S, PORT, STATIC
from .engine import FINAL
from .mcp_server import build
from .providers import PROVIDERS, ProviderError
from .service import UI, ApiError, Service

HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ORIGINS = {f"http://{h}" for h in HOSTS}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self'; "
       "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt option must not silently become a default


class MediaBody(Strict):
    prompt: str
    provider: str = Field(default="muse", description="muse (Muse) hoặc auto")
    model: str | None = None
    aspect_ratio: str | None = None
    image_paths: list[str] = Field(default_factory=list, description="Đường dẫn đầy đủ, trong thư mục người dùng")
    images: list[str] = Field(default_factory=list, description="Ảnh base64 hoặc data URL")
    save_to: str | None = Field(default=None, description="Chép kết quả vào file mới này, trong thư mục người dùng")


class ImageBody(MediaBody):
    style: Literal["phone", "as_written"] | None = Field(default=None, description="Chỉ cho Muse. phone (mặc định): như chụp bằng iPhone. as_written: giữ nguyên prompt")


class VideoBody(MediaBody):
    duration: int | None = None


def create_app(svc: Service, start_engine: bool = True) -> FastAPI:
    mcp = build(svc)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)

    def warm_up():
        """Start the Muse gateway in the background, so the first page or job does not wait for it."""
        row = svc.db.one("SELECT id FROM accounts WHERE provider='muse2api' AND enabled=1")
        if row:
            svc.account_check(row["id"])

    @asynccontextmanager
    async def lifespan(_app):
        if start_engine:
            svc.engine.start()
            threading.Thread(target=warm_up, name="muse-gateway", daemon=True).start()
        async with mcp.session_manager.run():
            yield
        svc.engine.stop_event.set()
        muse_gateway.stop()

    app = FastAPI(title="Muse Hub", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  description="Tạo video và ảnh qua Muse (muse.ai). Chỉ gọi được từ máy này, không cần khoá.")
    app.state.service = svc

    @app.exception_handler(ApiError)
    async def _api_error(r, e: ApiError):
        return JSONResponse({"error": outside.text(str(e)) if r.url.path.startswith("/v1") else str(e)}, e.status)

    @app.exception_handler(ProviderError)
    async def _provider_error(_r, e: ProviderError):
        return JSONResponse({"error": e.message, "code": e.code}, 502)

    @app.exception_handler(ValueError)
    async def _value_error(r, e: ValueError):
        return JSONResponse({"error": outside.text(str(e)) if r.url.path.startswith("/v1") else str(e)}, 422)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Host check stops DNS rebinding, Origin check stops other sites and other localhost ports.
        if request.headers.get("host", "").lower() not in HOSTS:
            return JSONResponse({"error": "Host không hợp lệ"}, 421)
        origin = request.headers.get("origin")
        if origin and origin.lower() not in ORIGINS:
            return JSONResponse({"error": "Origin không được phép"}, 403)
        length = request.headers.get("content-length")
        if request.method in ("POST", "PUT", "PATCH") and (not (length or "0").isdigit() or int(length or 0) > MAX_BODY_BYTES
                                                           or "chunked" in request.headers.get("transfer-encoding", "")):
            return JSONResponse({"error": "Nội dung quá lớn hoặc thiếu Content-Length"}, 413)
        # No key guards /v1 and /mcp, so a web page open in the browser must not reach them, not even with a plain GET.
        if request.url.path.startswith(("/v1", "/mcp")) and request.headers.get("sec-fetch-site", "none") not in ("none", "same-origin"):
            return JSONResponse({"error": "Website khác không được gọi Video Hub"}, 403)
        resp = await call_next(request)
        resp.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                             "Content-Security-Policy": CSP})
        if request.url.path.startswith(("/admin", "/v1")):
            resp.headers["Cache-Control"] = "no-store"
        else:  # the browser asks each time whether the page's files changed, so an updated hub never runs with old styles
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    def caller() -> dict:
        return svc.caller()

    def admin(request: Request) -> None:
        if request.method != "GET" and request.headers.get("x-hub-ui") != "1":
            raise ApiError(403, "Thiếu header X-Hub-UI")

    async def waited(job_id: str, wait: int) -> dict:
        end = time.monotonic() + max(0, min(wait, MAX_WAIT_S))
        while True:
            j = svc.find(job_id)
            if j["status"] in FINAL or time.monotonic() >= end:
                return svc.view(j)
            await asyncio.sleep(1)

    def job_file(job_id: str):
        v = svc.view(svc.find(job_id))
        if not v["file"]:
            raise ApiError(404, "Job này chưa có file")
        return FileResponse(v["file"], content_disposition_type="inline", filename=f"{job_id}{v['file'][v['file'].rfind('.'):]}")

    @app.get("/health", tags=["hub"])
    def health():
        return {"ok": True, "service": "video-hub", "version": VERSION}

    # ------------------------------------------------------------ /v1
    @app.post("/v1/videos", status_code=202, tags=["tạo"])
    def new_video(body: VideoBody, who=Depends(caller), idempotency_key: str | None = Header(default=None)):
        return svc.create(who, "video", body.model_dump(), idempotency_key)

    @app.post("/v1/images", status_code=202, tags=["tạo"])
    def new_image(body: ImageBody, who=Depends(caller), idempotency_key: str | None = Header(default=None)):
        return svc.create(who, "image", body.model_dump(), idempotency_key)

    @app.get("/v1/jobs", tags=["job"])
    def list_jobs(status: str | None = None, limit: int = 50, _who=Depends(caller)):
        return {"jobs": [outside.job(v) for v in svc.jobs(status, limit)]}

    @app.get("/v1/jobs/{job_id}", tags=["job"])
    async def get_job(job_id: str, wait: int = 0, _who=Depends(caller)):
        return outside.job(await waited(job_id, wait))

    @app.get("/v1/jobs/{job_id}/preview", tags=["job"])
    def get_preview(job_id: str, _who=Depends(caller)):
        """Ảnh JPEG nhỏ để soát kết quả; với clip là 6 khung hình rải đều."""
        return Response(svc.preview(job_id), media_type="image/jpeg")

    @app.get("/v1/jobs/{job_id}/file", tags=["job"])
    def get_file(job_id: str, _who=Depends(caller)):
        return job_file(job_id)

    def act(fn, job_id):
        ok, msg = fn(job_id)
        return JSONResponse({"ok": ok, "message": outside.text(msg)}, 200 if ok else 409)

    @app.post("/v1/jobs/{job_id}/cancel", tags=["job"])
    def cancel(job_id: str, _who=Depends(caller)):
        svc.find(job_id)
        return act(svc.engine.cancel, job_id)

    @app.post("/v1/jobs/{job_id}/recheck", tags=["job"])
    def recheck(job_id: str, _who=Depends(caller)):
        svc.find(job_id)
        return act(svc.engine.recheck, job_id)

    @app.get("/v1/providers", tags=["thư viện"])
    def providers(_who=Depends(caller)):
        return {"providers": [outside.source(p) for p in svc.providers()]}

    @app.get("/v1/library", tags=["thư viện"])
    def library(_who=Depends(caller)):
        return svc.library()

    @app.get("/v1/guides", tags=["thư viện"])
    def guides(_who=Depends(caller)):
        return {"guides": svc.guide_list()}

    @app.get("/v1/guides/{name:path}", tags=["thư viện"])
    def guide(name: str, _who=Depends(caller)):
        return {"name": name, "text": svc.guide(name)}

    # ------------------------------------------------------------ /admin
    adm = {"include_in_schema": False, "dependencies": [Depends(admin)]}

    @app.post("/admin/shutdown", **adm)
    def shutdown():
        app.state.shutdown()  # set by __main__.serve
        return {"ok": True}

    @app.get("/admin/overview", **adm)
    def overview():
        counts = {r["status"]: r["n"] for r in svc.db.all("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
        return {"counts": counts, "providers": svc.providers(), "recent": svc.jobs(None, 6)}

    @app.get("/admin/attention", **adm)
    def attention():
        """What the menu marks in red: muse.ai accounts that need new cookies."""
        svc.engine.refresh_muse()
        on = svc.db.one("SELECT 1 FROM accounts WHERE provider='muse2api' AND enabled=1")
        return {"accounts": PROVIDERS["muse2api"].signed_out if on else 0}

    @app.get("/admin/integration-prompt", **adm)
    def integration_prompt():
        text = (Path(__file__).parent / "static" / "integration-prompt.txt").read_text(encoding="utf-8")
        return {"text": text.replace("127.0.0.1:27900", f"127.0.0.1:{PORT}")}

    @app.get("/admin/providers", **adm)
    def provider_forms():
        return {"providers": [{"provider": p.name, "label": p.label, "kinds": p.kinds, "models": p.models, "fields": p.fields,
                               "secret_env": p.secret_env_allowed} for p in PROVIDERS.values()]}

    @app.get("/admin/accounts", **adm)
    def accounts():
        return {"accounts": [svc.account_view(a) for a in svc.db.all("SELECT * FROM accounts ORDER BY priority, created") if a["provider"] in PROVIDERS]}

    @app.post("/admin/accounts", status_code=201, **adm)
    def account_add(body: dict):
        return svc.account_save(None, body)

    @app.patch("/admin/accounts/{aid}", **adm)
    def account_edit(aid: str, body: dict):
        return svc.account_save(aid, body)

    @app.delete("/admin/accounts/{aid}", **adm)
    def account_delete(aid: str):
        svc.account_delete(aid)
        return {"ok": True}

    @app.post("/admin/accounts/{aid}/check", **adm)
    def account_check(aid: str):
        return svc.account_check(aid)

    @app.post("/admin/accounts/{aid}/login", **adm)
    def account_login(aid: str):
        a = svc.get_account(aid)
        if a["provider"] != "gflow":
            raise ApiError(422, "Chỉ tài khoản Google Flow cần đăng nhập")
        PROVIDERS["gflow"].login(svc.engine.account(a))
        return {"ok": True}

    def gateway(aid: str):
        a = svc.get_account(aid)
        if a["provider"] != "muse2api":
            raise ApiError(422, "Nguồn này không có tài khoản con")
        return PROVIDERS["muse2api"], svc.engine.account(a)

    @app.get("/admin/accounts/{aid}/sub", **adm)
    def sub_list(aid: str):
        p, a = gateway(aid)
        return p.sub_list(a)

    @app.post("/admin/accounts/{aid}/sub", status_code=201, **adm)
    def sub_add(aid: str, body: dict):
        p, a = gateway(aid)
        r = p.sub_add(a, str(body.get("label") or "")[:80], str(body.get("cookies") or ""))
        svc.account_check(aid)
        return r

    @app.patch("/admin/accounts/{aid}/sub/{sid}", **adm)
    def sub_edit(aid: str, sid: str, body: dict):
        p, a = gateway(aid)
        p.sub_update(a, sid, body.get("label"), body.get("enabled"), body.get("cookies"))
        svc.account_check(aid)
        return {"ok": True}

    @app.post("/admin/accounts/{aid}/sub/{sid}/quota", **adm)
    def sub_quota(aid: str, sid: str):
        p, a = gateway(aid)
        return {"quota": p.sub_quota(a, sid)}

    @app.post("/admin/accounts/{aid}/sub/{sid}/reset", **adm)
    def sub_reset(aid: str, sid: str):
        p, a = gateway(aid)
        p.sub_reset(a, sid)
        svc.account_check(aid)
        return {"ok": True}

    @app.delete("/admin/accounts/{aid}/sub/{sid}", **adm)
    def sub_delete(aid: str, sid: str):
        p, a = gateway(aid)
        p.sub_delete(a, sid)
        svc.account_check(aid)
        return {"ok": True}

    @app.get("/admin/jobs", **adm)
    def admin_jobs(status: str | None = None, limit: int = 100):
        owner = {r["id"]: "Web UI" if r["key_id"] == "ui" else "MCP/API" for r in svc.db.all("SELECT id, key_id FROM jobs")}
        # The history page asks for everything it shows, not only the last rows, hence the higher limit.
        return {"jobs": [{**j, "owner": owner[j["id"]]} for j in svc.jobs(status, limit, most=5000)]}

    @app.get("/admin/jobs/{job_id}", **adm)
    def admin_job(job_id: str):
        return svc.view(svc.find(job_id))

    @app.get("/admin/jobs/{job_id}/file", **adm)
    def admin_file(job_id: str):
        return job_file(job_id)

    @app.post("/admin/jobs/{job_id}/cancel", **adm)
    def admin_cancel(job_id: str):
        svc.find(job_id)
        return act(svc.engine.cancel, job_id)

    @app.post("/admin/jobs/{job_id}/recheck", **adm)
    def admin_recheck(job_id: str):
        svc.find(job_id)
        return act(svc.engine.recheck, job_id)

    @app.post("/admin/jobs/{job_id}/allow-resend", **adm)
    def admin_allow_resend(job_id: str):
        svc.find(job_id)
        return act(svc.engine.allow_resend, job_id)

    @app.delete("/admin/jobs/{job_id}", **adm)
    def admin_delete(job_id: str):
        svc.delete_job(job_id)
        return {"ok": True}

    @app.get("/admin/library", **adm)
    def admin_library():
        return {"voices": []}

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.mount("/", mcp_app)  # serves exactly /mcp
    return app
