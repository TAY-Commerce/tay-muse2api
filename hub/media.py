"""Input images and output files: decode checks, video probing, and the "is this really my clip" test."""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from . import proc
from .config import MAX_IMAGE_BYTES

FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


def inside(path: str | Path, roots: list[Path]) -> Path:
    """Resolved path if it lies in one of roots (symlinks and .. resolved first), else ValueError."""
    p = Path(path)
    if not p.is_absolute():
        raise ValueError(f"Cần đường dẫn đầy đủ: {path}")
    real = Path(os.path.realpath(p))
    if not any(real.is_relative_to(os.path.realpath(r)) for r in roots):
        raise ValueError(f"Đường dẫn nằm ngoài thư mục người dùng trên máy này: {path}")
    return real


def store_image(data: bytes, dest_stem: Path) -> Path:
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Mỗi ảnh tối đa 8 MB")
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
    except Exception as e:  # noqa: BLE001 - Pillow raises many types for a broken file
        raise ValueError("File không phải ảnh đọc được") from e
    if fmt not in FORMATS:
        raise ValueError("Chỉ nhận ảnh PNG, JPEG hoặc WebP")
    dest = dest_stem.with_suffix(FORMATS[fmt])
    dest.write_bytes(data)
    return dest


def decode_b64(text: str) -> bytes:
    try:
        return base64.b64decode(text.split(",", 1)[1] if text.startswith("data:") else text, validate=True)
    except (ValueError, IndexError) as e:
        raise ValueError("Ảnh base64 không hợp lệ") from e


def finish_image(src: Path, dest: Path) -> dict:
    """Decode fully, then save pixels only: the project's standing rule for every AI image."""
    with Image.open(src) as im:
        im.load()
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        clean = Image.frombytes(im.mode, im.size, im.tobytes())
    clean.save(dest, format="PNG")
    return {"width": clean.width, "height": clean.height}


def probe_video(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(path)],
                       capture_output=True, timeout=60, creationflags=proc.NO_WINDOW)
    try:
        d = json.loads(r.stdout)
        return {"width": d["streams"][0]["width"], "height": d["streams"][0]["height"],
                "duration": round(float(d["format"]["duration"]), 2)}
    except (ValueError, KeyError, IndexError) as e:
        raise ValueError("File tải về không phải video") from e


def preview(path: Path) -> bytes:
    """A small JPEG to look at: the image itself, or six frames across the clip, left to right."""
    if path.suffix == ".png":
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((1080, 1080))
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=85)
            return out.getvalue()
    fps = 6 / probe_video(path)["duration"]
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", f"fps={fps:.4f},scale=-2:480,tile=3x2", "-frames:v", "1",
                        "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"], capture_output=True, timeout=60, creationflags=proc.NO_WINDOW)
    if not r.stdout:
        raise ValueError("Không mở được clip để xem nhanh")
    return r.stdout


def start_match(video: Path, info: dict, image: Path) -> float | None:
    """Likeness of the first frame to the start image; None when their shapes differ too much to compare."""
    with Image.open(image) as im:
        ratio = im.width / im.height
    if abs(ratio / (info["width"] / info["height"]) - 1) > 0.05:
        return None
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(video), "-frames:v", "1", "-vf", "scale=64:112,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, timeout=60, creationflags=proc.NO_WINDOW).stdout
    if len(raw) != 64 * 112:
        return -1.0
    f = np.frombuffer(raw, np.uint8).reshape(112, 64).astype(float)
    with Image.open(image) as im:
        s = np.asarray(im.convert("L").resize((64, 112))).astype(float)
    f, s = f - f.mean(), s - s.mean()
    den = float(np.sqrt((f * f).sum() * (s * s).sum()))
    return round(float((f * s).sum() / den), 3) if den else -1.0


START_MATCH_MIN = 0.45  # own clips score 0.54 or more, clips a source mixed up 0.34 or less
