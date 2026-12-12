#!/usr/bin/env python3
"""
Document Toolbox: local web app (PDF/image tools).

Run from any folder:   python app.py
Finished files are stored in ./converted (inside the folder you start it from).
Uploads are processed in memory or a temporary folder and are never kept.
"""
import io
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, request, send_from_directory

# conversion code is imported unchanged from convert.py
APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
from convert import pdf_to_word_editable, pdf_to_word_exact  # noqa: E402
from tools.image_tools import compress_image, extension_for  # noqa: E402
from tools.pdf_tools import compress_pdf  # noqa: E402
from tools.handlers import HANDLERS  # noqa: E402
from tools.pdf_ops import ToolError, thumbnails  # noqa: E402

STORAGE = Path.cwd()                      # current running directory
CONVERTED = STORAGE / "converted"
CONVERTED.mkdir(exist_ok=True)

MAX_MB = 200
app = Flask(__name__, static_folder=str(APP_DIR / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 1024 * 1024

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


@app.before_request
def only_this_computer():
    """Block other websites from driving this local app (DNS-rebinding / cross-site requests)."""
    host = (request.host or "").rsplit(":", 1)[0] if not request.host.startswith("[") else request.host.split("]")[0] + "]"
    if host not in LOCAL_HOSTS:
        abort(403)
    origin = request.headers.get("Origin")
    if origin and urlparse(origin).netloc != request.host:
        abort(403)


def safe_stem(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^\w\-. ]+", "_", stem).strip(" ._") or "document"
    return stem[:80]


def unique(folder: Path, stem: str, suffix: str) -> Path:
    p = folder / f"{stem}{suffix}"
    n = 2
    while p.exists():
        p = folder / f"{stem} ({n}){suffix}"
        n += 1
    return p


def file_info(p: Path) -> dict:
    st = p.stat()
    return {"name": p.name, "size": st.st_size, "modified": int(st.st_mtime),
            "url": f"/download/{p.name}"}


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/files")
def files():
    items = sorted((p for p in CONVERTED.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    return jsonify([file_info(p) for p in items])


@app.post("/api/convert")
def convert():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="No file received."), 400
    if not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Only PDF files are supported."), 400
    mode = request.form.get("mode", "exact")
    if mode not in ("exact", "editable"):
        return jsonify(error="Invalid mode."), 400
    try:
        dpi = max(72, min(600, int(request.form.get("dpi", 300))))
    except ValueError:
        return jsonify(error="Invalid DPI."), 400

    stem = safe_stem(f.filename)
    out_path = unique(CONVERTED, stem + ("_exact" if mode == "exact" else ""), ".docx")

    t0 = time.time()
    try:
        with tempfile.TemporaryDirectory() as tmp:          # upload exists only while converting
            pdf_path = Path(tmp) / "input.pdf"
            f.save(pdf_path)
            if mode == "exact":
                pdf_to_word_exact(pdf_path, out_path, dpi)
            else:
                pdf_to_word_editable(pdf_path, out_path)
    except Exception as e:  # corrupt / encrypted PDF etc.
        out_path.unlink(missing_ok=True)
        app.logger.error("Conversion failed for %s: %s", stem, e)
        return jsonify(error="Could not read this PDF. It may be corrupted or password-protected."), 422
    info = file_info(out_path)
    info["seconds"] = round(time.time() - t0, 1)
    info["mode"] = mode
    return jsonify(info)


IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif")


def _num(name, default=None, lo=None, hi=None, cast=float):
    raw = (request.form.get(name) or "").strip()
    if raw == "":
        return default
    v = cast(raw)
    if lo is not None and v < lo or hi is not None and v > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return v


@app.post("/api/image/compress")
def image_compress():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="No file received."), 400
    if not f.filename.lower().endswith(IMAGE_EXTS):
        return jsonify(error="Unsupported image type (use JPG, PNG, WebP, BMP, TIFF or GIF)."), 400
    try:
        target_kb = _num("target_kb", None, 1, 200000)
        quality = _num("quality", 90, 1, 100, int)
        max_dim = _num("max_dim", None, 16, 30000, int)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    fmt = request.form.get("format", "keep")
    if fmt not in ("keep", "jpeg", "webp", "png"):
        return jsonify(error="Invalid format."), 400
    data = f.read()
    t0 = time.time()
    try:
        out, info = compress_image(data, target_kb=target_kb, quality=quality, out_format=fmt, max_dim=max_dim)
    except Exception as e:
        app.logger.error("Image compress failed: %s", e)
        return jsonify(error="Could not read this image."), 422
    ext = extension_for(info) if out is not data else Path(f.filename).suffix.lower()
    path = unique(CONVERTED, safe_stem(f.filename) + "_compressed", ext)
    path.write_bytes(out)
    res = file_info(path)
    res.update(info, seconds=round(time.time() - t0, 1))
    return jsonify(res)


@app.post("/api/pdf/compress")
def pdf_compress():
    f = request.files.get("file")
    if not f or not f.filename or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please upload a PDF."), 400
    mode = request.form.get("mode", "high")
    if mode not in ("lossless", "high", "balanced", "small", "custom", "target"):
        return jsonify(error="Invalid mode."), 400
    try:
        dpi = _num("dpi", 150, 36, 600, int)
        quality = _num("quality", 80, 10, 100, int)
        target_kb = _num("target_kb", None, 1, 2000000)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    if mode == "target" and not target_kb:
        return jsonify(error="Enter a target size in KB."), 400
    data = f.read()
    t0 = time.time()
    try:
        out, info = compress_pdf(data, mode=mode if mode != "target" else "high", dpi=dpi, quality=quality,
                                 target_kb=target_kb if mode == "target" else None,
                                 password=request.form.get("password") or None)
    except ValueError as e:                       # password problems: safe to show
        return jsonify(error=str(e)), 400
    except Exception as e:
        app.logger.error("PDF compress failed: %s", e)
        return jsonify(error="Could not read this PDF. It may be corrupted or password-protected."), 422
    path = unique(CONVERTED, safe_stem(f.filename) + "_compressed", ".pdf")
    path.write_bytes(out)
    res = file_info(path)
    res.update(info, seconds=round(time.time() - t0, 1))
    return jsonify(res)



def _zip(outputs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        used = set()
        for name, data in outputs:
            n, k = name, 2
            while n in used:
                n = f"{Path(name).stem} ({k}){Path(name).suffix}"; k += 1
            used.add(n)
            z.writestr(n, data)
    return buf.getvalue()


@app.post("/api/tool/<name>")
def run_tool(name):
    handler = HANDLERS.get(name)
    if handler is None:
        abort(404)
    uploads = request.files.getlist("files") or request.files.getlist("file")
    files = [(f.filename, f.read()) for f in uploads if f and f.filename]
    if not files:
        return jsonify(error="Please choose a file first."), 400
    t0 = time.time()
    try:
        outputs, message = handler(files, request.form)
    except ToolError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        app.logger.error("Tool %s failed: %s", name, e)
        return jsonify(error="Something went wrong while processing this file."), 422
    if len(outputs) == 1:
        out_name, payload = outputs[0]
    else:
        out_name, payload = f"{Path(files[0][0]).stem}_{name}.zip", _zip(outputs)
    path = unique(CONVERTED, safe_stem(out_name), Path(out_name).suffix.lower())
    path.write_bytes(payload)
    res = file_info(path)
    res.update(message=message, seconds=round(time.time() - t0, 1))
    return jsonify(res)


@app.post("/api/pdf/thumbs")
def pdf_thumbs():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="Please choose a PDF."), 400
    try:
        return jsonify(thumbnails(f.read()))
    except ToolError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        app.logger.error("Thumbnails failed: %s", e)
        return jsonify(error="Could not read this PDF."), 422


@app.get("/download/<path:name>")
def download(name):
    # send_from_directory blocks path traversal
    return send_from_directory(CONVERTED, name, as_attachment=True)


@app.delete("/api/files/<path:name>")
def delete(name):
    p = (CONVERTED / name).resolve()
    if p.parent != CONVERTED.resolve() or not p.is_file():
        abort(404)
    p.unlink()
    return jsonify(ok=True)


def free_port(start: int) -> int:
    """Port 5000 is often taken (macOS AirPlay Receiver). Use the next free one."""
    import socket
    for port in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


if __name__ == "__main__":
    import os
    port = free_port(int(os.environ.get("PORT", 5000)))
    print(f"Storage folder : {STORAGE}")
    print(f"Open           : http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False)
