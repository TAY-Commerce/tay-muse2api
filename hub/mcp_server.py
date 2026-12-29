"""MCP tools (Streamable HTTP at /mcp), same rules as REST. Create tools return at once with a job id."""
from __future__ import annotations

import asyncio
import time
from typing import Literal

from mcp.server.mcpserver import Context, Image, MCPServer

from . import outside
from .config import MAX_WAIT_S
from .service import ApiError, Service

Source = Literal["muse", "auto"]
INSTRUCTIONS = """Muse Hub makes videos and images through muse.ai for projects on this PC.
Flow: hub_status, then create_video / create_image (returns a job id at once), then get_job with wait_seconds=50 until
`finished` is true.
Concurrency & Fair Queueing:
- Multiple requests are distributed evenly across all active muse.ai accounts (1 request per active account at a time).
- If requests > active accounts, extra requests automatically wait in the queue (`status: "queued"`, `finished: false`).
  This is normal, NOT an error: keep calling `get_job(job_id, wait_seconds=50)` until `finished` is true, and report
  `progress` (phase, ahead, eta_seconds). Never cancel, fail, or re-create a job just because it is waiting in line.
- If accounts > proxies, only the first N accounts (matching the proxy count) stay active while excess accounts are paused.
When finished, look_at_result to check it before calling it done. save_to = a new file inside your project.
Status `unknown` or `download_failed`: use recheck_job, do not create it again."""


def build(svc: Service) -> MCPServer:
    mcp = MCPServer("muse-hub", instructions=INSTRUCTIONS)

    async def call(ctx: Context, fn, *args):
        """Run a service call off the event loop; turn its refusals into readable tool answers."""
        try:
            who = svc.caller()
            return await asyncio.to_thread(fn, who, *args)
        except (ApiError, ValueError) as e:
            return {"error": outside.text(str(e))}

    @mcp.tool()
    async def hub_status(ctx: Context) -> dict:
        """Muse provider status, models, readiness, and queue (making, waiting, at_once)."""
        return await call(ctx, lambda _who: {"providers": [outside.source(p) for p in svc.providers()]})

    @mcp.tool()
    async def create_video(ctx: Context, prompt: str, save_to: str, provider: Source = "muse",
                           image_paths: list[str] | None = None, model: str | None = None,
                           aspect_ratio: str = "9:16", duration: int | None = None,
                           idempotency_key: str | None = None) -> dict:
        """Create one video with Muse (muse.ai). image_paths = up to 1 reference image (first frame).
        image_paths and save_to are absolute paths under the user's home folder; save_to must be a new .mp4."""
        body = {"prompt": prompt, "image_paths": image_paths or [], "provider": provider, "model": model,
                "aspect_ratio": aspect_ratio, "duration": duration, "save_to": save_to}
        return await call(ctx, svc.create, "video", body, idempotency_key)

    @mcp.tool()
    async def create_image(ctx: Context, prompt: str, save_to: str, provider: Source = "muse",
                           image_paths: list[str] | None = None, model: str | None = None,
                           aspect_ratio: str = "9:16", style: Literal["phone", "as_written"] | None = None,
                           idempotency_key: str | None = None) -> dict:
        """Create one image with Muse (muse.ai). image_paths = up to 4 reference images.
        aspect_ratio: 9:16, 16:9, 1:1, 3:4 or 4:3. style='phone' (default) or 'as_written'.
        save_to must be a new .png under the user's home folder."""
        body = {"prompt": prompt, "image_paths": image_paths or [], "provider": provider, "model": model,
                "aspect_ratio": aspect_ratio, "style": style, "save_to": save_to}
        return await call(ctx, svc.create, "image", body, idempotency_key)

    @mcp.tool()
    async def get_job(ctx: Context, job_id: str, wait_seconds: int = 0) -> dict:
        """One job. wait_seconds (max 50) waits for it to finish; call again while `finished` is false."""
        end = time.monotonic() + max(0, min(wait_seconds, MAX_WAIT_S))
        while True:
            j = await call(ctx, lambda _who: svc.show(svc.find(job_id)))
            if j.get("finished", True) or time.monotonic() >= end:
                return j
            await asyncio.sleep(1)

    @mcp.tool(structured_output=False)
    async def look_at_result(ctx: Context, job_id: str):
        """See a finished image, or six frames spread over a finished clip, as one small picture."""
        r = await call(ctx, lambda _who: svc.preview(job_id))
        return Image(data=r, format="jpeg") if isinstance(r, bytes) else r

    @mcp.tool()
    async def list_jobs(ctx: Context, status: str | None = None, limit: int = 20) -> dict:
        """Recent jobs, newest first."""
        return await call(ctx, lambda _who: {"jobs": [outside.job(v) for v in svc.jobs(status, limit)]})

    @mcp.tool()
    async def cancel_job(ctx: Context, job_id: str) -> dict:
        """Cancel a queued or running job."""
        def go(_who):
            svc.find(job_id)
            ok, msg = svc.engine.cancel(job_id)
            return {"ok": ok, "message": outside.text(msg)}
        return await call(ctx, go)

    @mcp.tool()
    async def recheck_job(ctx: Context, job_id: str) -> dict:
        """Ask Muse again about a job in `unknown` or `download_failed`. Never creates or charges a new one."""
        def go(_who):
            svc.find(job_id)
            ok, msg = svc.engine.recheck(job_id)
            return {"ok": ok, "message": outside.text(msg)}
        return await call(ctx, go)

    return mcp
