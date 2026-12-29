"""What other projects may see. They order media and get files; how the hub makes them stays in here."""
from __future__ import annotations

import re
from pathlib import Path

from .config import REPO

# Compared on Muse, 25/12/2026: naming an iPhone alone still gives an advert; describing how a phone takes a picture does not.
PHONE_STYLE = """Unedited photo straight from someone's iPhone camera roll. Shot on the iPhone main camera, 24mm wide, with deep focus: \
the background is as sharp as the subject, no background blur. A quick snapshot, slightly tilted, framing a little off, nothing styled or \
arranged for the photo; an ordinary lived-in place, clean, with a few everyday things left around. Only the light that was there, uneven, \
with phone auto exposure and white balance: bright areas slightly blown out, faint grain in the shadows, true muted colours. Real skin with \
pores and small flaws, real creases in fabric. Not a studio, stock or advertising photo; no retouching, no cinematic grading, no captions or \
watermark, no real brand names or shop signs in the background."""
GUIDES = {"iphone-photos": ("docs/iphone-photo-prompts.md", "Cách viết prompt để ảnh như chụp bằng iPhone. Đọc trước khi tạo ảnh"),
          "video-angles": ("docs/video-angle-formulas.md", "7 góc video và cách viết prompt"),
          "storytelling": ("docs/angle-story-playbook.md", "Cách kể chuyện của từng góc video"),
          "uk-compliance": ("docs/uk-ad-compliance.md", "Quảng cáo ở UK được và không được nói gì"),
          "covers": ("docs/tiktok-cover-style.md", "Ảnh cover TikTok")}
LIBRARY = "library:"  # library:amy/amy-front.png stands for a character image kept by the hub
SOURCE_DOWN = {"no_account", "no_credit", "bad_key", "not_signed_in", "not_installed", "unreachable", "upstream_quota_exhausted",
               "upstream_auth_failed", "no_account_available", "upstream_not_connected"}
_NAMES = [(r"(?i)gateway muse|muse2api", "Muse"), (r"(?i)\bgflow(-cli)?\b", "Google Flow"), (r"(?i)vieneu", "voice"), (r" \(\.env\)", ""),
          (r",? ?xem (\S*[\\/]\S+|\S+\.(log|md))", ""), (r"[A-Za-z]:[\\/][^\s\"']*video-ai[^\s\"']*", "[hub]")]
_INSIDE = re.compile(r"scripts/|\.py\b|\.json\b|config/|outputs/|products/|docs/|characters/|\bcast/|\.md\b|SAFE_|--\w|video-train|_analysis|last_verified|(?i:pipeline|kvapi|gemini|chatgpt|vieneu|token|cookie)")


def text(s: str | None) -> str | None:
    for pattern, new in _NAMES if s else ():
        s = re.sub(pattern, new, s)
    return s


def job(v: dict) -> dict:
    out = {k: v[k] for k in ("id", "kind", "status", "finished", "provider", "file_url", "error_code", "can_recheck", "created_at", "started_at", "finished_at",
                               "progress")}
    out["params"] = {k: x for k, x in v["params"].items() if k in ("prompt", "text", "voice_id", "model", "aspect_ratio", "duration", "style", "save_to")}
    result = v["result"] or {}
    out["result"] = {k: result[k] for k in ("width", "height", "duration", "save_error") if k in result}
    # The hub's own copy is reached through file_url, never by its path.
    out["file"] = v["file"] if v["file"] and not Path(v["file"]).is_relative_to(REPO) else None
    out["error"] = (f"Nguồn {v['provider']} tạm thời chưa dùng được. Báo người dùng xem trang Tài khoản của Video Hub."
                    if v["error_code"] in SOURCE_DOWN else text(v["error"]))
    return out


def source(p: dict) -> dict:
    return {"provider": p["provider"], "name": p["label"], "makes": p["kinds"], "models": p["models"], "ready": p["ready"], "queue": p["queue"]}


def guide_files() -> dict[str, tuple[Path, str]]:
    people = {f"character-{f.parent.name}": (f, f"Nhân vật {f.parent.name}") for f in sorted((REPO / "characters").glob("*/*.md")) if f.stem == f.parent.name}
    return {name: (REPO / path, about) for name, (path, about) in GUIDES.items()} | people


def guide(path: Path) -> str:
    """The know-how without lines about tools and files of this repo."""
    out, block = [], None
    for line in path.read_text(encoding="utf-8").replace("{PHONE_STYLE}", PHONE_STYLE).splitlines():
        if line.lstrip().startswith("```"):
            if block is None:
                block = [line]
            else:
                if not any(_INSIDE.search(x) for x in block):
                    out += [*block, line]
                block = None
        elif block is not None:
            block.append(line)
        elif not _INSIDE.search(re.sub(r"\]\([^)]*\)", "]", line)):
            out.append(re.sub(r"\[([^\]]*)\]\(\.[^)]*\)", r"\1", line))
    s = re.sub(r"\s*\([^()\n]*Khánh[^()\n]*\)", "", "\n".join(out)).replace("Khánh", "chủ kênh")
    return re.sub(r"\n{3,}", "\n\n", s)
