"""PDF -> text, so reports, filings and papers can be quoted like any web page."""

from __future__ import annotations

import io
import re

MAX_PDF_BYTES = 25_000_000
MAX_PDF_PAGES = 60


class PdfError(RuntimeError):
    pass


def _reflow(text: str) -> str:
    """PDF text comes back one visual line at a time; join the lines so sentences are whole again."""
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # words hyphenated across a line break
    return re.sub(r"\s+", " ", text).strip()


def extract_pdf(raw: bytes, max_pages: int = MAX_PDF_PAGES) -> dict:
    """Returns {"title", "text", "pages", "pages_read"}; one line of text per page."""
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise PdfError("reading PDFs needs pypdf: pip install pypdf") from e
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PdfError("the PDF is password-protected")
        total = len(reader.pages)
        pages = [_reflow(reader.pages[i].extract_text() or "") for i in range(min(total, max_pages))]
        title = str((reader.metadata.title if reader.metadata else "") or "").strip()
    except PdfError:
        raise
    except Exception as e:  # noqa: BLE001 - pypdf raises many types on damaged files
        raise PdfError(f"could not parse the PDF ({type(e).__name__})") from e
    text = "\n".join(p for p in pages if p)
    if not text:
        raise PdfError("the PDF has no text layer (scanned images?)")
    return {"title": title, "text": text, "pages": total, "pages_read": len(pages)}
