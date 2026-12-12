# Document Toolbox

12 tools in one simple local web app. Nothing leaves your computer.

## Run
    python -m pip install -r requirements.txt
    python app.py
Open the address it prints (http://127.0.0.1:5000, or the next free port).
Python 3.12 or 3.13 recommended. Finished files are saved in ./converted next to where you start the app.

## Tools
Convert:      PDF to Word | Images to PDF | PDF to images
Make smaller: Compress image (target KB) | Compress PDF (presets, target KB, custom DPI/quality, password PDFs)
Organize:     Merge PDFs | Split PDF | Rotate / reorder / delete pages (visual page editor)
Edit/protect: Add watermark | Add page numbers | Protect with password (AES-256) | Remove password

## Interface
Plain HTML + Bootstrap 5.3 (responsive, light/dark). Bootstrap is saved in static/vendor so the app
works offline. To load it from a CDN instead, change the <link> in static/index.html to
https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css

## Privacy and safety
- Uploads are processed in memory or a temporary folder and are not kept. Only finished files are
  saved in ./converted (delete them from the home screen).
- The server listens on this computer only and rejects requests whose Host or Origin is not local,
  so other websites cannot use it.

## Notes
- Merge, split, reorder, rotate, watermark, page numbers and password tools never re-compress
  page content, so quality does not change.
- Images to PDF embeds JPEG/PNG files as they are (no quality loss).
- Watermark text uses a standard Latin font (no Hindi or other scripts yet).
- Protected PDFs: use "Remove password" first, except Compress PDF which has its own password box.
- The page editor handles up to 400 pages; use Split first for larger files.

## Add a tool
Add an entry to TOOLS in static/index.html and a handler in tools/handlers.py.

## Layout
    app.py              server + API
    convert.py          PDF -> Word
    tools/image_tools.py, pdf_tools.py (compression), pdf_ops.py (everyday PDF tools), handlers.py
    static/index.html   interface
