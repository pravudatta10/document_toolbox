#!/usr/bin/env python3
"""
PDF -> Word converter with two fidelity modes.

  editable : text stays real, editable text (fonts, colours, images, tables, layout
             are rebuilt as closely as Word allows). Uses pdf2docx.
  exact    : every page is rendered at high DPI and placed on a page of identical size.
             Looks 100% identical (colours, watermark, fonts, images) and exports back
             to PDF identically, but the content is a picture (not editable).

Usage:
  python convert.py input.pdf [--mode editable|exact] [-o out.docx]
  python convert.py input.pdf --mode exact --dpi 300
"""
import argparse
import io
import sys
from pathlib import Path

try:
    import pymupdf as fitz  # modern PyMuPDF name (avoids clash with the unrelated "fitz" pip package)
except ImportError:  # older PyMuPDF
    import fitz


# ----------------------------------------------------------------------------
# WORD
# ----------------------------------------------------------------------------
def pdf_to_word_editable(pdf_path: Path, out_path: Path) -> None:
    from pdf2docx import Converter

    cv = Converter(str(pdf_path))
    try:
        cv.convert(str(out_path), start=0, end=None)
    finally:
        cv.close()



def _make_floating_behind_text(shape) -> None:
    """Turn an inline picture into a page-anchored picture behind text at (0,0)."""
    from lxml import etree
    inline = shape._inline
    WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
    anchor = etree.SubElement(inline.getparent(), WP + "anchor", attrib={
        "distT": "0", "distB": "0", "distL": "0", "distR": "0", "simplePos": "0",
        "relativeHeight": "0", "behindDoc": "1", "locked": "1",
        "layoutInCell": "1", "allowOverlap": "1"})
    etree.SubElement(anchor, WP + "simplePos", x="0", y="0")
    ph = etree.SubElement(anchor, WP + "positionH", relativeFrom="page")
    etree.SubElement(ph, WP + "posOffset").text = "0"
    pv = etree.SubElement(anchor, WP + "positionV", relativeFrom="page")
    etree.SubElement(pv, WP + "posOffset").text = "0"
    anchor.append(inline.find(WP + "extent"))
    etree.SubElement(anchor, WP + "effectExtent", l="0", t="0", r="0", b="0")
    etree.SubElement(anchor, WP + "wrapNone")
    anchor.append(inline.find(WP + "docPr"))
    frame_pr = inline.find(WP + "cNvGraphicFramePr")
    if frame_pr is not None:
        anchor.append(frame_pr)
    for child in list(inline):
        if child.tag.endswith("graphic"):
            anchor.append(child)
    inline.getparent().remove(inline)

def pdf_to_word_exact(pdf_path: Path, out_path: Path, dpi: int = 300) -> None:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.shared import Pt, Emu

    src = fitz.open(str(pdf_path))
    if src.needs_pass:
        raise ValueError("PDF is password-protected")
    doc = Document()
    zoom = dpi / 72.0

    for i, page in enumerate(src):
        w_pt, h_pt = page.rect.width, page.rect.height
        if i == 0:
            section = doc.sections[0]
        else:
            section = doc.add_section(WD_SECTION.NEW_PAGE)

        section.page_width = Pt(w_pt)
        section.page_height = Pt(h_pt)
        for side in ("left_margin", "right_margin", "top_margin", "bottom_margin",
                     "header_distance", "footer_distance"):
            setattr(section, side, Emu(0))

        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        png = io.BytesIO(pix.tobytes("png"))

        para = doc.paragraphs[-1] if i == 0 and doc.paragraphs else doc.add_paragraph()
        pf = para.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = 1
        run = para.add_run()
        shape = run.add_picture(png, width=Pt(w_pt), height=Pt(h_pt))
        _make_floating_behind_text(shape)  # exact page-sized, pinned at (0,0)
        para.paragraph_format.line_spacing = Pt(1)  # tiny paragraph -> no blank pages
    doc.save(str(out_path))


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="PDF -> Word")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--mode", choices=["editable", "exact"], default="editable")
    ap.add_argument("--dpi", type=int, default=300, help="render DPI for exact mode")
    ap.add_argument("-o", "--output", type=Path)
    a = ap.parse_args()

    if not a.pdf.exists():
        sys.exit(f"File not found: {a.pdf}")
    out = a.output or a.pdf.with_name(a.pdf.stem + ("_exact" if a.mode == "exact" else "") + ".docx")

    (pdf_to_word_exact(a.pdf, out, a.dpi) if a.mode == "exact"
     else pdf_to_word_editable(a.pdf, out))
    print(f"Created: {out}")


if __name__ == "__main__":
    main()
