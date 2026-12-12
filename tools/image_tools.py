"""
Image compression tools (Pillow only).

Quality rules
  * EXIF rotation is applied, the ICC colour profile is kept.
  * Target-size mode picks the HIGHEST quality that fits; it only shrinks the
    pixel dimensions when quality 50 still does not fit (quality below that
    looks worse than a slightly smaller image).
  * If the result would be larger than the original (same format, no resize),
    the original bytes are returned untouched.
"""
from __future__ import annotations

import io
import math
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = None  # large scans are legitimate input

MIN_GOOD_QUALITY = 50
FORMATS = {"jpeg": "JPEG", "jpg": "JPEG", "webp": "WEBP", "png": "PNG"}
EXT = {"JPEG": ".jpg", "WEBP": ".webp", "PNG": ".png"}


def _flatten(img: Image.Image) -> Image.Image:
    """JPEG has no alpha: composite on white (only when alpha is present)."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    if img.mode not in ("RGB", "L"):
        return img.convert("RGB")
    return img


def _encode(img: Image.Image, fmt: str, quality: int, icc: Optional[bytes], exif: Optional[bytes] = None) -> bytes:
    buf = io.BytesIO()
    kw = {}
    if icc:
        kw["icc_profile"] = icc
    if fmt == "JPEG":
        _flatten(img).save(buf, "JPEG", quality=quality, optimize=True, progressive=True, **kw)
    elif fmt == "WEBP":
        img.save(buf, "WEBP", quality=quality, method=4, **kw)
    else:  # PNG, always lossless
        img.save(buf, "PNG", optimize=True, **kw)
    return buf.getvalue()


_POOL = ThreadPoolExecutor(max_workers=max(2, os.cpu_count() or 4))


def _largest_quality_that_fits(img, fmt, target, icc, lo=MIN_GOOD_QUALITY, hi=100):
    """Highest quality in [lo, hi] with size <= target, or (None, None).
    Two parallel rounds (coarse step 8, then step 1 inside the winning gap) instead of ~7 serial encodes."""
    def run(qs):
        return dict(zip(qs, _POOL.map(lambda q: _encode(img.copy(), fmt, q, icc), qs)))  # copy(): Pillow images are not thread-safe

    coarse = sorted(set(range(lo, hi + 1, 8)) | {hi})
    res = run(coarse)
    fits = [q for q in coarse if len(res[q]) <= target]
    if not fits:
        return None, None
    q0 = max(fits)
    if q0 == hi:
        return res[q0], q0
    nxt = min(q for q in coarse if q > q0)
    fine = list(range(q0 + 1, nxt))
    res.update(run(fine))
    best = max(q for q in res if len(res[q]) <= target)
    return res[best], best


def _resize(img: Image.Image, scale: float) -> Image.Image:
    w, h = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    return img.resize((w, h), Image.LANCZOS)


def compress_image(data: bytes, *, target_kb: Optional[float] = None, quality: int = 90,
                   out_format: str = "keep", max_dim: Optional[int] = None) -> tuple[bytes, dict]:
    before = len(data)
    src = Image.open(io.BytesIO(data))
    src_fmt = (src.format or "JPEG").upper()
    src_fmt = {"MPO": "JPEG"}.get(src_fmt, src_fmt)
    icc = src.info.get("icc_profile")
    img = ImageOps.exif_transpose(src)  # bake in orientation
    img.load()

    fmt = src_fmt if out_format in ("keep", "", None) else FORMATS[out_format.lower()]
    if fmt not in EXT:                       # BMP, TIFF, GIF ... -> sensible default
        fmt = "PNG" if img.mode in ("RGBA", "LA", "P") else "JPEG"

    resized = False
    if max_dim and max(img.size) > max_dim:
        img = _resize(img, max_dim / max(img.size))
        resized = True

    info = {"format": fmt, "target_met": None, "quality": None, "scaled": resized, "lossless": fmt == "PNG"}
    out: Optional[bytes] = None

    if target_kb:
        target = int(target_kb * 1024)
        if fmt == "PNG":
            out = _encode(img, fmt, 0, icc)
            if len(out) > target:                        # PNG can't trade quality: quantise, then scale
                work = img
                for _ in range(8):
                    has_a = "A" in work.getbands()
                    pal = work.convert("RGBA" if has_a else "RGB").quantize(256, method=Image.FASTOCTREE)
                    cand = _encode(pal, "PNG", 0, icc)
                    out, info["lossless"] = cand, False
                    if len(cand) <= target:
                        break
                    work = _resize(work, max(0.5, math.sqrt(target / len(cand)) * 0.97))
                    info["scaled"] = True
        else:
            work = img
            cand, q = _largest_quality_that_fits(work, fmt, target, icc)
            if cand is None:
                # Quality 50 at full size does not fit. Find the LARGEST dimensions that fit at a good
                # reference quality (70) instead of crushing quality, then raise quality again at that size.
                REF_Q = 70
                lo_s, hi_s = 0.05, 1.0
                for _ in range(7):
                    mid = (lo_s + hi_s) / 2
                    if len(_encode(_resize(img, mid), fmt, REF_Q, icc)) <= target:
                        lo_s = mid
                    else:
                        hi_s = mid
                work = _resize(img, lo_s)
                info["scaled"] = True
                cand, q = _largest_quality_that_fits(work, fmt, target, icc)
            if cand is not None:
                out, info["quality"] = cand, q
            if out is None:                              # extreme target: last resort, low quality
                cand, q = _largest_quality_that_fits(work, fmt, target, icc, lo=1)
                out, info["quality"] = (cand or _encode(work, fmt, 1, icc)), (q or 1)
        info["target_met"] = len(out) <= target
    else:
        out = _encode(img, fmt, int(quality), icc)
        info["quality"] = None if fmt == "PNG" else int(quality)

    # never make things worse
    if len(out) >= before and fmt == src_fmt and not resized and not info["scaled"] and not target_kb:
        out = data
        info["note"] = "Already well optimised - original kept unchanged."

    w, h = Image.open(io.BytesIO(out)).size
    info.update(before=before, after=len(out), width=w, height=h)
    return out, info


def extension_for(info: dict) -> str:
    return EXT.get(info["format"], ".jpg")
