"""muse.ai through the hub's own muse2api gateway (see muse_gateway.py), which holds the muse.ai accounts.

In the hub's account table this source is one fixed row; the accounts a person adds live inside the gateway ("sub" accounts).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from .. import muse_gateway, outside, proxy_relay
from .base import Provider, ProviderError, download, http, pick, redact

SUB_FIELDS = ("id", "label", "enabled", "status", "available", "success_count", "fail_count", "last_used_at", "cooldown_until")


NO_ACCOUNTS = "Chưa có tài khoản muse.ai nào"
STYLES = ("phone", "as_written")  # images: like an iPhone photo, or the prompt exactly as sent


def quota_view(q) -> dict:
    return {k: q.get(k) for k in ("plan", "weekly_used_pct", "resets_at", "checked_at")} if isinstance(q, dict) else {}


def parse_cookies(text: str) -> dict:
    """Cookie header, {"name": "value"} JSON, or a browser cookie-export list -> {name: value}."""
    text = (text or "").strip()
    if text[:1] in "[{" and text:
        data = json.loads(text)
        if isinstance(data, list):
            data = {str(c["name"]): str(c.get("value", "")) for c in data}
        cookies = {str(k): str(v) for k, v in data.items()}
    else:
        cookies = dict(part.strip().split("=", 1) for part in re.sub(r"(?i)^cookie:\s*", "", text).split(";") if "=" in part)
    cookies = {k: v for k, v in cookies.items() if v}
    if not cookies:
        raise ValueError("Không đọc được cookie: dán chuỗi Cookie, hoặc JSON xuất từ trình duyệt")
    return cookies


class Muse2api(Provider):
    name = "muse2api"
    public = "muse"
    label = "Muse"
    kinds = ("video", "image")
    can_cancel = True
    fields = [{"name": "secret", "label": "Danh sách Proxy (mỗi dòng 1 proxy)", "type": "textarea",
               "hint": "Thêm 1 hoặc nhiều proxy (NordVPN, SOCKS5, HTTPS, HTTP), mỗi dòng 1 proxy. Nếu số tài khoản > số proxy, các tài khoản dư sẽ tự động dừng."}]
    counts = (0, 0)  # usable, all: as of the last time the gateway was asked
    capacity: dict = {}  # kind -> orders its accounts can work on at once
    summary, signed_out, asked = "", 0, 0.0
    models = {"video": ["muse-video"], "image": ["muse-image"]}

    def validate(self, kind, p, n_images):
        out = {"model": pick(p.get("model"), self.models[kind], "model", self.models[kind][0])}
        if kind == "video":
            if n_images > 1:
                raise ValueError("muse2api chỉ nhận 1 ảnh, làm khung hình đầu")
            out["aspect_ratio"] = pick(p.get("aspect_ratio"), ("9:16", "16:9"), "aspect_ratio", "9:16")
            out["duration"] = int(p.get("duration") or 8)
            if not 1 <= out["duration"] <= 60:
                raise ValueError("duration từ 1 đến 60 giây")
        else:
            if n_images > 4:
                raise ValueError("muse2api nhận tối đa 4 ảnh tham chiếu")
            out["aspect_ratio"] = pick(p.get("aspect_ratio"), ("1:1", "16:9", "9:16", "3:4", "4:3"), "aspect_ratio", "9:16")
            out["style"] = pick(p.get("style"), STYLES, "style", "phone")
        return out

    def _call(self, acc, method, path, body=None, timeout=60.0, params=None) -> dict:
        try:
            muse_gateway.ensure()
        except muse_gateway.GatewayError as e:
            raise ProviderError("unreachable", str(e), sent=False, retry=True) from e
        try:
            with http(timeout) as c:
                r = c.request(method, muse_gateway.BASE + path, json=body, params=params, headers={"Authorization": f"Bearer {muse_gateway.KEY}"})
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise ProviderError("unreachable", "Không kết nối được gateway Muse, xem data/muse2api/gateway.log", sent=False, retry=True) from e
        except httpx.HTTPError as e:
            raise ProviderError("network", f"Mất kết nối giữa chừng với gateway Muse: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                err = r.json().get("error") or {}
                msg = str(err.get("message") if isinstance(err, dict) else err)
            except (ValueError, AttributeError):
                msg = r.text[:200]
            raise ProviderError(f"http_{r.status_code}", f"Muse: {msg}", sent=r.status_code >= 500,
                                retry=r.status_code == 429)
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError("bad_reply", "Gateway Muse trả về dữ liệu không đọc được") from e

    def check(self, acc):
        self.sub_list(acc)
        usable, summary = self.counts[0], self.summary
        if acc["secret"]:
            locs = proxy_relay.countries()
            if any(c is None for c in locs):
                bad = [f"#{i + 1}" for i, c in enumerate(locs) if c is None]
                return {"ok": False, "detail": {}, "summary": f"Proxy {', '.join(bad)} không kết nối được: Muse sẽ không chạy tới khi proxy sống lại hoặc được thay"}
            summary += f", đi qua {len(locs)} proxy ({', '.join(locs)})"
        return {"ok": usable > 0, "detail": {}, "summary": summary}

    def submit(self, acc, kind, p, images):
        try:
            subs = self.sub_list(acc)["accounts"]
        except ProviderError as e:  # nothing was ordered yet, whatever went wrong here
            raise ProviderError("unreachable", e.message, sent=False, retry=True) from e
        if not any(a["enabled"] and a["status"] != "invalid" for a in subs):  # a resting one is fine: the gateway waits for it
            raise ProviderError("no_account", "Muse chưa có tài khoản muse.ai nào đang bật và còn đăng nhập", sent=False, pause=True)
        refs = [f"data:{mimetypes.guess_type(f.name)[0]};base64,{base64.b64encode(f.read_bytes()).decode()}" for f in images]
        body = {"prompt": p["prompt"], "model": p["model"], "size": p["aspect_ratio"]}
        if kind == "video":
            body["duration"] = p["duration"]
            if refs:
                body["image"] = refs[0]
            t = self._call(acc, "POST", "/v1/videos", body, timeout=120)
        else:
            body |= {"n": 1, "async": True}
            if p["style"] == "phone":
                body["prompt"] = f"{p['prompt'].rstrip()}\n\n{outside.PHONE_STYLE}"
            if refs:
                body["image"] = refs
            t = self._call(acc, "POST", "/v1/images/generations", body, timeout=120)
        if not t.get("id"):
            raise ProviderError("no_id", "muse2api nhận yêu cầu nhưng không trả id")
        return str(t["id"])

    def poll(self, acc, kind, upstream_id):
        uid = quote(upstream_id, safe="")
        t = None
        try:
            if kind == "video":
                t = self._call(acc, "GET", f"/v1/videos/{uid}", timeout=30)
            else:
                t = self._call(acc, "GET", f"/v1/images/generations/{uid}", timeout=30)
        except ProviderError as e:
            if e.code != "http_404":
                raise
        if t is None:
            return {"status": "lost", "code": "not_found", "error": "Gateway Muse không còn job này"}
        status = t.get("status")
        if status == "succeeded":
            res = t.get("result") or {}
            url = res.get("url") or ((res.get("data") or [{}])[0].get("url")) or ""
            return {"status": "done", "media": urlparse(url).path}
        if status in ("failed", "cancelled"):
            err = t.get("error") or {}
            code = str(err.get("code") or "") if isinstance(err, dict) else ""
            if code == "interrupted":  # the gateway restarted while muse.ai may still have been rendering
                return {"status": "lost", "code": code, "error": "Gateway Muse khởi động lại khi đang tạo; muse.ai có thể đã tạo xong clip"}
            if code == "upstream_not_delivered":  # no confirmation is not a refusal: muse.ai may be making it
                return {"status": "lost", "code": code, "error": "Muse không xác nhận đã nhận yêu cầu nên Hub không tự gửi lại. "
                        "Thường là chưa tạo gì; xem trên muse.ai rồi hãy cho tạo lại."}
            msg = str(err.get("message") if isinstance(err, dict) else err) or "muse2api báo lỗi"
            if code == "upstream_not_connected":
                msg = "Muse đang mất kết nối tới máy chủ làm việc. Chưa gửi yêu cầu nào, có thể tạo lại sau ít phút."
            if code == "upstream_quota_exhausted" or "cooling down" in msg:
                msg = f"Không tài khoản Muse nào đang bật tạo được: hết lượt hoặc muse.ai chặn theo khu vực. Muse báo: {msg}"
            return {"status": "failed", "code": code or status, "error": msg}
        return {"status": "running"}

    def fetch(self, acc, media, dest: Path):
        base = muse_gateway.BASE
        if not re.fullmatch(r"/v1/media/[A-Za-z0-9._-]+", media):
            raise ProviderError("bad_media_url", "muse2api trả đường dẫn file lạ")

        def same_origin(url):
            if url != base + media:
                raise ProviderError("bad_media_url", "muse2api chuyển hướng sang địa chỉ khác")
        download(base + media, dest, check=same_origin,
                 headers={"Authorization": f"Bearer {muse_gateway.KEY}"})

    def cancel(self, acc, upstream_id):
        uid = quote(upstream_id, safe="")
        self._call(acc, "POST", f"/admin/tasks/{uid}/cancel", timeout=30)
        return True

    def refresh(self, acc):
        """Bring the numbers above up to date, quickly or not at all."""
        if muse_gateway.running() and time.monotonic() - self.asked > 10:
            self.asked = time.monotonic()
            try:
                self.sub_list(acc, timeout=3)
            except ProviderError:
                pass  # the last answer stays in use

    def slots(self, kind):
        n = self.capacity.get(kind)
        return None if n is None else max(n, 1)  # with none left, one job goes ahead and brings back the reason

    # ------------------------------------------------------------ muse.ai accounts inside the gateway
    def _allocate_proxies(self, acc, out: list[dict]) -> int:
        """Distribute proxies evenly across enabled accounts; if accounts > proxies, stop excess accounts."""
        proxies = proxy_relay.parse_list(acc.get("secret"))
        if not proxies:
            for row in out:
                row["proxy_slot"] = "Mạng trực tiếp" if row["enabled"] else "Đã dừng"
            return 0
        enabled_rows = [r for r in out if r["enabled"]]
        stopped_excess = 0
        for idx, row in enumerate(enabled_rows):
            if idx >= len(proxies):
                self._call(acc, "PATCH", f"/admin/accounts/{quote(row['id'], safe='')}", {"enabled": False})
                row["enabled"] = False
                row["available"] = False
                row["proxy_slot"] = "Đã dừng (thiếu proxy)"
                stopped_excess += 1
            else:
                row["proxy_slot"] = f"Proxy #{(idx % len(proxies)) + 1}"
        for row in out:
            if not row["enabled"] and "proxy_slot" not in row:
                row["proxy_slot"] = "Đã dừng"
        return stopped_excess

    def sub_list(self, acc, timeout: float = 30) -> dict:
        out, now = [], time.time()
        if not muse_gateway.worth_starting():
            self.counts, self.capacity, self.signed_out, self.summary = (0, 0), {}, 0, NO_ACCOUNTS
            return {"accounts": [], "summary": self.summary}
        answer = self._call(acc, "GET", "/admin/accounts", timeout=timeout)
        for a in answer.get("data") or []:
            row = {k: a.get(k) for k in SUB_FIELDS}
            row["last_error"] = redact(a.get("last_error") or "")[:240]
            row["available"] = bool(a.get("enabled")) and a.get("status") != "invalid" \
                and not (a.get("status") == "cooling" and (a.get("cooldown_until") or 0) > now)
            row["quota"] = quota_view((a.get("meta") or {}).get("quota"))
            meta = a.get("meta") or {}
            row["rest_until"] = meta.get("rest_until")
            row["video_limit_until"] = ((meta.get("limits") or {}).get("video") or {}).get("until")
            # muse.ai ends a login 30 days after sign-in; the earlier of these two is the day new cookies are needed.
            ends = [v for k, v in (a.get("cookie_expires") or {}).items() if k in ("hatch_sess", "hatch_native_auth_device") and v]
            row["login_ends"] = min(ends, default=None)
            out.append(row)
        stopped_excess = self._allocate_proxies(acc, out)
        self.counts = (sum(a["available"] for a in out), len(out))
        self.capacity = answer.get("capacity") or {}
        self.signed_out = sum(bool(a["enabled"]) and a["status"] == "invalid" for a in out)
        no_video = [a for a in out if a["available"] and (a["video_limit_until"] or 0) > now]
        resting = [a for a in out if a["available"] and a not in no_video and (a["rest_until"] or 0) > now]
        parts = [f"{self.counts[0] - len(no_video) - len(resting)}/{len(out)} tài khoản muse.ai sẵn sàng"]
        parts += [f"{n} {what}" for n, what in ((len(resting), "tạm nghỉ do lỗi"), (len(no_video), "hết lượt video"),
                                               (self.signed_out, "cần cookie mới"), (stopped_excess, "dừng do thiếu proxy")) if n]
        self.summary = ", ".join(parts) if out else NO_ACCOUNTS
        return {"accounts": out, "summary": self.summary}

    def sub_add(self, acc, label: str, cookies: str) -> dict:
        r = self._call(acc, "POST", "/admin/accounts", {"label": label, "cookies": parse_cookies(cookies)})
        return {"id": (r.get("account") or {}).get("id"), "missing_cookies": r.get("missing_cookies") or []}

    def sub_update(self, acc, sub_id: str, label=None, enabled=None, cookies=None) -> None:
        body = {k: v for k, v in (("label", label), ("enabled", enabled)) if v is not None}
        if cookies:
            body["cookies"] = parse_cookies(cookies)
        self._call(acc, "PATCH", f"/admin/accounts/{quote(sub_id, safe='')}", body)

    def sub_quota(self, acc, sub_id: str) -> dict:
        """Read the usage page of one muse.ai account now. It makes nothing, so it costs nothing."""
        try:
            r = self._call(acc, "GET", f"/admin/accounts/{quote(sub_id, safe='')}/quota", params={"refresh": "true"}, timeout=150)
        except ProviderError as e:
            if e.code == "http_409":
                raise ProviderError("busy", "Tài khoản đang tạo clip. Kiểm tra lại khi clip xong.", sent=False) from e
            raise
        quota = quota_view(r.get("quota"))
        if quota.get("weekly_used_pct") is None:
            raise ProviderError("no_quota", "Không đọc được quota trên muse.ai. Thử lại sau, hoặc nạp cookie mới nếu lặp lại.", sent=False)
        return quota

    def sub_reset(self, acc, sub_id: str) -> None:
        self._call(acc, "POST", f"/admin/accounts/{quote(sub_id, safe='')}/reset")

    def sub_delete(self, acc, sub_id: str) -> None:
        self._call(acc, "DELETE", f"/admin/accounts/{quote(sub_id, safe='')}")
