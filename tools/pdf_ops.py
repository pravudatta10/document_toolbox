"""
Everyday PDF operations (PyMuPDF + Pillow). Every function takes/returns bytes.
Nothing here re-compresses page content, so quality is never changed.
"""
from __future__ import annotations

import base64
import io
from typing import Optional

try:
    import pymupdf
except ImportError:  # old PyMuPDF
    import fitz as pymupdf
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = None


class ToolError(Exception):
    """A problem the user can fix (shown as-is in the UI)."""


# ---------------------------------------------------------------- helpers
def open_pdf(data: bytes, password: Optional[str] = None):
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise ToolError("This file could not be read as a PDF.")
    if doc.needs_pass:
        if not password:
            raise ToolError("This PDF is password-protected. Use 'Unlock PDF' first, or enter the password.")
        if not doc.authenticate(password):
            raise ToolError("Wrong password.")
    return doc


def save_bytes(doc, **kw) -> bytes:
    kw.setdefault("garbage", 3)
    kw.setdefault("deflate", True)
    kw.setdefault("encryption", pymupdf.PDF_ENCRYPT_NONE)
    return doc.tobytes(**kw)


def parse_pages(spec: str, n: int) -> list[int]:
    """'1-3,5,8-' -> 0-based page indexes (order kept). Empty spec = all pages."""
    spec = (spec or "").strip()
    if not spec:
        return list(range(n))
    out: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                a = int(a) if a else 1
                b = int(b) if b else n
            else:
                a = b = int(part)
        except ValueError:
            raise ToolError(f"'{part}' is not a valid page or range. Example: 1-3,5,8-")
        if a < 1 or b > n or a > b:
            raise ToolError(f"Pages must be between 1 and {n} (you entered '{part}').")
        out.extend(range(a - 1, b))
    if not out:
        raise ToolError("No pages selected.")
    return out


def _ranges(spec: str, n: int) -> list[list[int]]:
    groups = []
    for part in spec.replace(" ", "").split(","):
        if part:
            groups.append(parse_pages(part, n))
    if not groups:
        raise ToolError("Enter the page ranges, for example 1-3,4-6")
    return groups


def _copy_pages(src, indexes: list[int]):
    out = pymupdf.open()
    for i in indexes:
        out.insert_pdf(src, from_page=i, to_page=i)
    return out


# ---------------------------------------------------------------- merge / split / organize
def merge(pdfs: list[bytes]) -> bytes:
    if len(pdfs) < 2:
        raise ToolError("Add at least two PDF files to merge.")
    out = pymupdf.open()
    for i, data in enumerate(pdfs, 1):
        src = open_pdf(data)
        out.insert_pdf(src)
        src.close()
    return save_bytes(out)


def split(data: bytes, mode: str, n: int, ranges: str, stem: str) -> list[tuple[str, bytes]]:
    src = open_pdf(data)
    total = len(src)
    if mode == "each":
        groups = [[i] for i in range(total)]
    elif mode == "every":
        n = max(1, int(n))
        groups = [list(range(i, min(i + n, total))) for i in range(0, total, n)]
    else:
        groups = _ranges(ranges, total)
    if len(groups) == 1 and len(groups[0]) == total:
        raise ToolError("That would keep every page in one file. Choose a smaller range.")
    outs = []
    for g in groups:
        label = f"page_{g[0] + 1}" if len(g) == 1 else f"pages_{g[0] + 1}-{g[-1] + 1}"
        doc = _copy_pages(src, g)
        outs.append((f"{stem}_{label}.pdf", save_bytes(doc)))
        doc.close()
    return outs


def organize(data: bytes, plan: list[dict]) -> bytes:
    """plan = [{'i': original page index, 'r': extra rotation in degrees}, ...] in the wanted order."""
    src = open_pdf(data)
    if not plan:
        raise ToolError("All pages were removed. Keep at least one page.")
    out = pymupdf.open()
    for item in plan:
        i, r = int(item["i"]), int(item.get("r", 0)) % 360
        if not 0 <= i < len(src):
            raise ToolError("Invalid page in the plan.")
        out.insert_pdf(src, from_page=i, to_page=i)
        if r:
            p = out[-1]
            p.set_rotation((p.rotation + r) % 360)
    return save_bytes(out)


def thumbnails(data: bytes, width: int = 160, max_pages: int = 400) -> dict:
    doc = open_pdf(data)
    n = len(doc)
    thumbs = []
    for i in range(min(n, max_pages)):
        page = doc[i]
        z = width / max(page.rect.width, 1)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
        thumbs.append({
            "w": pix.width, "h": pix.height,
            "src": "data:image/jpeg;base64," + base64.b64encode(pix.tobytes("jpeg")).decode(),
        })
    return {"pages": n, "shown": len(thumbs), "thumbs": thumbs}


# ---------------------------------------------------------------- images <-> pdf
_PAGE = {"a4": (595.28, 841.89), "letter": (612, 792)}


def images_to_pdf(images: list[tuple[str, bytes]], size: str = "a4", margin_mm: float = 0) -> bytes:
    if not images:
        raise ToolError("Add at least one image.")
    doc = pymupdf.open()
    margin = margin_mm * 72 / 25.4
    for name, data in images:
        try:
            im = Image.open(io.BytesIO(data))
            fmt = (im.format or "").upper()
            orient = im.getexif().get(0x0112, 1)
            if fmt in ("JPEG", "PNG") and orient in (1, None) and im.mode in ("RGB", "L", "P", "CMYK", "RGBA", "LA"):
                stream, w, h = data, im.width, im.height       # embed original bytes: zero quality change
                dpi = (im.info.get("dpi") or (150, 150))[0] or 150
            else:
                im = ImageOps.exif_transpose(im)
                if im.mode not in ("RGB", "L", "RGBA", "LA"):
                    im = im.convert("RGBA" if "transparency" in im.info else "RGB")
                buf = io.BytesIO()
                im.save(buf, "PNG" if "A" in im.mode else "JPEG", **({} if "A" in im.mode else {"quality": 95}))
                stream, w, h = buf.getvalue(), im.width, im.height
                dpi = (im.info.get("dpi") or (150, 150))[0] or 150
        except Exception:
            raise ToolError(f"'{name}' is not a readable image.")
        if size == "fit":
            pw, ph = max(w * 72 / dpi, 72), max(h * 72 / dpi, 72)
            page = doc.new_page(width=pw + 2 * margin, height=ph + 2 * margin)
        else:
            pw, ph = _PAGE.get(size, _PAGE["a4"])
            if w > h:
                pw, ph = ph, pw                                # landscape image -> landscape page
            page = doc.new_page(width=pw, height=ph)
        box = pymupdf.Rect(margin, margin, page.rect.width - margin, page.rect.height - margin)
        scale = min(box.width / w, box.height / h)
        rw, rh = w * scale, h * scale
        x0, y0 = box.x0 + (box.width - rw) / 2, box.y0 + (box.height - rh) / 2
        page.insert_image(pymupdf.Rect(x0, y0, x0 + rw, y0 + rh), stream=stream)
    return save_bytes(doc)


def pdf_to_images(data: bytes, fmt: str, dpi: int, pages: str, stem: str) -> list[tuple[str, bytes]]:
    doc = open_pdf(data)
    idx = parse_pages(pages, len(doc))
    z = dpi / 72.0
    outs = []
    width = len(str(len(doc)))
    for i in idx:
        pix = doc[i].get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
        if fmt == "jpg":
            outs.append((f"{stem}_page_{i + 1:0{width}d}.jpg", pix.tobytes("jpeg", jpg_quality=95)))
        else:
            outs.append((f"{stem}_page_{i + 1:0{width}d}.png", pix.tobytes("png")))
    return outs


# ---------------------------------------------------------------- watermark / page numbers
_COLORS = {"grey": (0.5, 0.5, 0.5), "red": (0.85, 0.1, 0.1), "blue": (0.1, 0.3, 0.8),
           "black": (0, 0, 0), "green": (0.1, 0.55, 0.25)}


def _upright(page):
    """Drawing code assumes an unrotated page; bake any rotation into the content first."""
    if page.rotation:
        page.remove_rotation()


def watermark(data: bytes, text: str, opacity: int, size: int, angle: int, color: str,
              layout: str, pages: str) -> bytes:
    text = (text or "").strip()
    if not text:
        raise ToolError("Enter the watermark text.")
    doc = open_pdf(data)
    idx = parse_pages(pages, len(doc))
    rgb = _COLORS.get(color, _COLORS["grey"])
    op = max(0.05, min(1.0, opacity / 100))
    for i in idx:
        page = doc[i]
        _upright(page)
        r = page.rect
        tw = pymupdf.get_text_length(text, fontname="helv", fontsize=size)
        spots = [pymupdf.Point(r.width / 2, r.height / 2)]
        if layout == "tiled":
            stepx, stepy = tw * 1.5 + 40, size * 4
            spots = []
            y = stepy / 2
            row = 0
            while y < r.height + stepy:
                x = (stepx / 2) if row % 2 == 0 else 0
                while x < r.width + stepx:
                    spots.append(pymupdf.Point(x, y))
                    x += stepx
                y += stepy
                row += 1
        for c in spots:
            start = pymupdf.Point(c.x - tw / 2, c.y + size * 0.3)
            page.insert_text(start, text, fontsize=size, fontname="helv", color=rgb, fill_opacity=op,
                             morph=(c, pymupdf.Matrix(angle)) if angle else None, overlay=True)
    return save_bytes(doc)


def page_numbers(data: bytes, position: str, fmt: str, start: int, size: int, skip_first: bool) -> bytes:
    doc = open_pdf(data)
    n = len(doc)
    for i in range(n):
        if skip_first and i == 0:
            continue
        num = start + i - (1 if skip_first else 0)
        total = start + n - 1 - (1 if skip_first else 0)
        text = {"plain": f"{num}", "page": f"Page {num}", "of": f"Page {num} of {total}",
                "slash": f"{num} / {total}"}.get(fmt, f"{num}")
        page = doc[i]
        _upright(page)
        r = page.rect
        tw = pymupdf.get_text_length(text, fontname="helv", fontsize=size)
        m = 28
        vert, horiz = position.split("-")
        y = m + size if vert == "top" else r.height - m
        x = {"left": m, "center": (r.width - tw) / 2, "right": r.width - m - tw}[horiz]
        page.insert_text(pymupdf.Point(x, y), text, fontsize=size, fontname="helv", color=(0.15, 0.15, 0.15), overlay=True)
    return save_bytes(doc)


# ---------------------------------------------------------------- security
def protect(data: bytes, password: str) -> bytes:
    if not password or len(password) < 4:
        raise ToolError("Use a password of at least 4 characters.")
    doc = open_pdf(data)
    return doc.tobytes(garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                       user_pw=password, owner_pw=password)


def unlock(data: bytes, password: str) -> bytes:
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        if not password:
            raise ToolError("Enter the PDF's password.")
        if not doc.authenticate(password):
            raise ToolError("Wrong password.")
    elif not doc.is_encrypted:
        raise ToolError("This PDF is not password-protected.")
    return save_bytes(doc)
