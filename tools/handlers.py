"""Glue between HTTP form fields and the PDF operations. One handler per tool name."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import pdf_ops as ops
from .pdf_ops import ToolError


def _stem(name: str) -> str:
    s = re.sub(r"[^\w\-. ]+", "_", Path(name).stem).strip(" ._") or "document"
    return s[:80]


def _int(form, key, default, lo, hi):
    raw = (form.get(key) or "").strip()
    if raw == "":
        return default
    try:
        v = int(float(raw))
    except ValueError:
        raise ToolError(f"'{key}' must be a number.")
    if not lo <= v <= hi:
        raise ToolError(f"'{key}' must be between {lo} and {hi}.")
    return v


def h_merge(files, form):
    return [("merged.pdf", ops.merge([d for _, d in files]))], f"Merged {len(files)} files."


def h_split(files, form):
    name, data = files[0]
    outs = ops.split(data, form.get("mode", "each"), _int(form, "n", 2, 1, 10000), form.get("ranges", ""), _stem(name))
    return outs, f"Created {len(outs)} PDF files (in a ZIP)." if len(outs) > 1 else None


def h_organize(files, form):
    name, data = files[0]
    try:
        plan = json.loads(form.get("plan", "[]"))
    except ValueError:
        raise ToolError("Invalid page plan.")
    return [(f"{_stem(name)}_organized.pdf", ops.organize(data, plan))], None


def h_images2pdf(files, form):
    margin = {"none": 0, "small": 10, "normal": 20}.get(form.get("margin", "none"), 0)
    pdf = ops.images_to_pdf(files, form.get("size", "a4"), margin)
    return [("images.pdf", pdf)], f"Created a PDF from {len(files)} image(s)."


def h_pdf2images(files, form):
    name, data = files[0]
    outs = ops.pdf_to_images(data, form.get("format", "png"), _int(form, "dpi", 150, 36, 600),
                             form.get("pages", ""), _stem(name))
    return outs, f"Created {len(outs)} image(s)" + (" (in a ZIP)." if len(outs) > 1 else ".")


def h_watermark(files, form):
    name, data = files[0]
    out = ops.watermark(data, form.get("text", ""), _int(form, "opacity", 25, 5, 100), _int(form, "size", 60, 8, 300),
                        _int(form, "angle", 45, 0, 90), form.get("color", "grey"), form.get("layout", "center"),
                        form.get("pages", ""))
    return [(f"{_stem(name)}_watermarked.pdf", out)], None


def h_pagenumbers(files, form):
    name, data = files[0]
    out = ops.page_numbers(data, form.get("position", "bottom-center"), form.get("format", "plain"),
                           _int(form, "start", 1, 0, 100000), _int(form, "size", 11, 6, 40),
                           form.get("skip_first") in ("1", "true", "on"))
    return [(f"{_stem(name)}_numbered.pdf", out)], None


def h_protect(files, form):
    name, data = files[0]
    pw = form.get("password", "")
    if pw != form.get("password2", pw):
        raise ToolError("The two passwords do not match.")
    return [(f"{_stem(name)}_protected.pdf", ops.protect(data, pw))], "The new PDF needs this password to open. Keep it safe: it cannot be recovered."


def h_unlock(files, form):
    name, data = files[0]
    return [(f"{_stem(name)}_unlocked.pdf", ops.unlock(data, form.get("password", "")))], "Saved a copy without the password."


HANDLERS = {
    "merge": h_merge, "split": h_split, "organize": h_organize,
    "images2pdf": h_images2pdf, "pdf2images": h_pdf2images,
    "watermark": h_watermark, "pagenumbers": h_pagenumbers,
    "protect": h_protect, "unlock": h_unlock,
}
