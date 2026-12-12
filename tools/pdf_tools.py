"""
PDF compression (PyMuPDF + Pillow).

Pipeline
  1. Lossless clean-up: dead objects, duplicate objects, deflate, object streams.
  2. Optional image re-sampling (only if requested by the preset):
       * images above the DPI cap are down-sampled, never up-sampled
       * photos -> JPEG at the preset quality; graphics/screenshots stay lossless
       * images with transparency masks, bi-level masks, CMYK and JPEG2000 are left alone
       * a new image is used only if it is really smaller than the original
  3. Target-size mode tries a ladder of (DPI, quality) settings from best to
     smallest and keeps the best one that fits (binary search, ~3 passes).
Text and vector graphics are never touched, so they stay sharp at any zoom.
Image work runs on a thread pool (Pillow releases the GIL) for speed.
"""
from __future__ import annotations

import io
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

try:
    import pymupdf
except ImportError:  # old PyMuPDF
    import fitz as pymupdf
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

PRESETS = {
    "lossless": None,          # no image changes at all
    "high":     (300, 90),     # visually identical, typical 20-50 % smaller on photo PDFs
    "balanced": (150, 80),     # screen/e-mail quality
    "small":    (96, 65),      # smallest sensible
}
# best -> smallest, used by target-size mode
LADDER = [(300, 92), (300, 88), (250, 85), (200, 82), (150, 80), (120, 72), (96, 65), (72, 55)]

_POOL = ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 4)))


def _is_photo(img: Image.Image) -> bool:
    thumb = img.convert("RGB")
    thumb.thumbnail((128, 128))
    return len(set(thumb.getdata())) > 1500


def _recompress(job):
    """Worker. Returns (xref, new_bytes | None)."""
    xref, data, ext, max_w_in, dpi_cap, quality, orig_size, has_alpha = job
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        if has_alpha:                                   # keep transparency: lossless PNG, only ever down-sample
            eff = img.width / max_w_in if max_w_in > 0 else 0
            if not dpi_cap or eff <= dpi_cap * 1.05:
                return xref, None
            scale = dpi_cap / eff
            img = img.convert("RGBA").resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "PNG", optimize=True)
            out = buf.getvalue()
            return (xref, out) if len(out) < orig_size * 0.97 else (xref, None)
        if img.mode in ("RGBA", "LA", "CMYK", "1") or (img.mode == "P" and "transparency" in img.info):
            return xref, None
        eff_dpi = img.width / max_w_in if max_w_in > 0 else 0
        changed = False
        if dpi_cap and eff_dpi > dpi_cap * 1.05:
            scale = dpi_cap / eff_dpi
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
            changed = True
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        icc = img.info.get("icc_profile")
        if ext in ("jpg", "jpeg") and not changed and quality >= 90:
            return xref, None   # untouched JPEG at near-identical quality: re-encoding only adds loss
        if ext in ("jpg", "jpeg") or _is_photo(img):
            img.save(buf, "JPEG", quality=quality, optimize=True, progressive=False,
                     **({"icc_profile": icc} if icc else {}))
        else:
            img.save(buf, "PNG", optimize=True)
        out = buf.getvalue()
        return (xref, out) if len(out) < orig_size * 0.97 else (xref, None)
    except Exception:
        return xref, None


def _collect(doc):
    """Unique candidate images with the largest on-page width (inches)."""
    cands = {}
    for pno in range(len(doc)):
        page = doc[pno]
        for im in page.get_images(full=True):
            xref, smask = im[0], im[1]
            try:
                rects = page.get_image_rects(xref)
            except Exception:
                rects = []
            width_in = max((r.width for r in rects), default=0) / 72.0
            c = cands.get(xref)
            if c is None:
                cands[xref] = {"page": pno, "w_in": width_in, "smask": smask}
            else:
                c["w_in"] = max(c["w_in"], width_in)
    return cands


def _one_pass(pdf_bytes: bytes, dpi: Optional[int], quality: int, password: Optional[str] = None) -> bytes:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.needs_pass:
            if not password:
                raise ValueError("This PDF is password-protected. Enter its password.")
            if not doc.authenticate(password):
                raise ValueError("Wrong password.")
        if dpi is not None:
            jobs, pages = [], {}
            for xref, c in _collect(doc).items():
                pages[xref] = c["page"]
                try:
                    if c["smask"]:                          # image + soft mask -> RGBA PNG
                        base = pymupdf.Pixmap(doc, xref)
                        if base.colorspace is None or base.colorspace.n != 3 or base.alpha:
                            continue
                        pix = pymupdf.Pixmap(base, pymupdf.Pixmap(doc, c["smask"]))
                        data = pix.tobytes("png")
                        orig = len(doc.xref_stream_raw(xref)) + len(doc.xref_stream_raw(c["smask"]))
                        if orig < 8 * 1024:
                            continue
                        jobs.append((xref, data, "png", c["w_in"], dpi, quality, orig, True))
                        continue
                    ex = doc.extract_image(xref)
                except Exception:
                    continue
                if not ex or ex.get("ext") not in ("jpeg", "jpg", "png") or ex.get("bpc", 8) == 1 \
                        or ex.get("colorspace", 3) == 4 or len(ex["image"]) < 8 * 1024:
                    continue
                jobs.append((xref, ex["image"], ex["ext"], c["w_in"], dpi, quality, len(ex["image"]), False))
            for xref, new in _POOL.map(_recompress, jobs):
                if new:
                    try:
                        doc[pages[xref]].replace_image(xref, stream=new)
                    except Exception:
                        pass
        return doc.tobytes(garbage=4, clean=True, deflate=True, deflate_images=True,
                           deflate_fonts=True, use_objstms=1, encryption=pymupdf.PDF_ENCRYPT_NONE)
    finally:
        doc.close()


def compress_pdf(pdf_bytes: bytes, *, mode: str = "high", dpi: Optional[int] = None,
                 quality: Optional[int] = None, target_kb: Optional[float] = None,
                 password: Optional[str] = None) -> tuple[bytes, dict]:
    before = len(pdf_bytes)
    info = {"mode": mode, "target_met": None, "dpi": None, "quality": None}

    if target_kb:
        target = int(target_kb * 1024)
        lo, hi, best, best_setting = 0, len(LADDER) - 1, None, None
        floor = _one_pass(pdf_bytes, None, 0, password)                    # lossless result (best possible quality)
        if len(floor) <= target:
            best, best_setting = floor, (None, None)
        else:
            while lo <= hi:                                      # first ladder step that fits
                mid = (lo + hi) // 2
                d, q = LADDER[mid]
                out = _one_pass(pdf_bytes, d, q, password)
                if len(out) <= target:
                    best, best_setting, hi = out, (d, q), mid - 1
                else:
                    lo = mid + 1
            if best is None:                                     # not reachable: give the smallest we can
                d, q = LADDER[-1]
                best, best_setting = _one_pass(pdf_bytes, d, q, password), (d, q)
        out = best
        info["dpi"], info["quality"] = best_setting
        info["target_met"] = len(out) <= target
        info["mode"] = "target size"
    elif mode == "custom":
        out = _one_pass(pdf_bytes, int(dpi or 150), int(quality or 80), password)
        info["dpi"], info["quality"] = int(dpi or 150), int(quality or 80)
    else:
        preset = PRESETS[mode]
        if preset is None:
            out = _one_pass(pdf_bytes, None, 0, password)
        else:
            out = _one_pass(pdf_bytes, *preset, password)
            info["dpi"], info["quality"] = preset

    if len(out) >= before:                                       # never return something bigger
        out = pdf_bytes
        info["note"] = "Already well optimised - original kept unchanged."
    info.update(before=before, after=len(out))
    return out, info
