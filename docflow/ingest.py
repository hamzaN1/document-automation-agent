"""Turn an uploaded file into page text and page images.

* Digital PDFs: text comes from the PDF text layer (exact, free, instant).
* Scanned PDFs and photos: no text layer, so Tesseract OCR runs on rendered pages
  when it's installed. In `auto` mode the LLM extractor reads the page images
  directly instead, which handles skew, stamps and handwriting far better than OCR.
"""

from __future__ import annotations

import io
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageOps

log = logging.getLogger(__name__)

PDF_TYPES = {".pdf"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
SUPPORTED = PDF_TYPES | IMAGE_TYPES
MIN_TEXT_CHARS = 40  # fewer alphanumerics than this = treat the page as a scan


class UnsupportedFile(ValueError):
    pass


@dataclass
class PreparedDocument:
    path: Path
    kind: str  # "pdf" | "image"
    pages_text: list[str] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)  # PNG per page
    text_source: str = "none"  # "pdf_text" | "ocr" | "none"

    @property
    def text(self) -> str:
        return "\n\n".join(
            f"--- page {i} ---\n{t}" for i, t in enumerate(self.pages_text, 1) if t.strip()
        )

    @property
    def has_text(self) -> bool:
        return sum(c.isalnum() for c in self.text) >= MIN_TEXT_CHARS


def ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def ocr_png(png: bytes) -> str:
    import pytesseract

    return pytesseract.image_to_string(Image.open(io.BytesIO(png)), config="--psm 6")


def _to_png(img: Image.Image, max_side: int = 2000) -> bytes:
    img = ImageOps.exif_transpose(img).convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def prepare(
    path: Path, *, max_pages: int = 4, dpi: int = 150, use_ocr: bool = True
) -> PreparedDocument:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise UnsupportedFile(f"Unsupported file type '{suffix}'. Use PDF or an image.")

    if suffix in PDF_TYPES:
        doc = PreparedDocument(path=path, kind="pdf")
        with pdfplumber.open(path) as pdf:
            doc.pages_text = [(p.extract_text() or "") for p in pdf.pages[:max_pages]]
        pdf = pdfium.PdfDocument(str(path))
        try:
            for i in range(min(len(pdf), max_pages)):
                doc.images.append(_to_png(pdf[i].render(scale=dpi / 72).to_pil()))
        finally:
            pdf.close()
        if doc.has_text:
            doc.text_source = "pdf_text"
            return doc
        doc.pages_text = []
    else:
        doc = PreparedDocument(path=path, kind="image")
        with Image.open(path) as img:
            doc.images.append(_to_png(img))

    if use_ocr and ocr_available():
        doc.pages_text = [ocr_png(png) for png in doc.images]
        doc.text_source = "ocr" if doc.has_text else "none"
    return doc
