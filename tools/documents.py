"""Reading PDF and Word documents: their text for read_file and view_file, and pictures of PDF pages that are
scanned images (no text in them) so an agent can still read them by looking.

PyMuPDF reads PDFs; python-docx reads Word (.docx). Old .doc files and password-protected PDFs aren't readable.
"""
import os
import re

DOCUMENT_EXTS = (".pdf", ".docx")
MAX_CHARS = 20000
MAX_PAGE_IMAGES = 6
SCANNED_CHARS = 20  # a page with a picture and less text than this is a scan (a picture of text)


def _pages(spec: str, count: int) -> list[int]:
    """Page numbers (from 1) for "3", "2-5" or "1,4,7-8"; every page when empty."""
    if not str(spec or "").strip():
        return list(range(1, count + 1))
    wanted: list[int] = []
    for part in str(spec).replace(" ", "").split(","):
        found = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not found:
            raise ValueError(f"'{spec}' isn't a page range (e.g. 2, 1-3 or 1,4,6)")
        first, last = int(found.group(1)), int(found.group(2) or found.group(1))
        wanted += [n for n in range(first, last + 1) if 1 <= n <= count and n not in wanted]
    if not wanted:
        raise ValueError(f"there's no page {spec}; it has {count} page(s)")
    return wanted


def _cut(text: str) -> str:
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + f"\n[... cut after {MAX_CHARS} characters: ask for fewer pages]"


def pdf(path: str, pages: str = "") -> tuple[str, bool, int]:
    """(the text of the pages, whether they look scanned, the page count)."""
    import pymupdf

    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError("it's password-protected")
        numbers = _pages(pages, doc.page_count)
        texts = {n: doc[n - 1].get_text().strip() for n in numbers}
        # a scanned page: a picture with (almost) no text on it; short pages of real text are fine
        scans = sum(1 for n in numbers if len(re.sub(r"\s", "", texts[n])) < SCANNED_CHARS and doc[n - 1].get_images())
        count = doc.page_count
    text = "\n\n".join(f"--- page {n} ---\n{t}" for n, t in texts.items())
    return _cut(text), scans > len(numbers) / 2, count


def pdf_images(path: str, pages: str = "") -> list[tuple[int, bytes]]:
    """JPEGs of up to MAX_PAGE_IMAGES pages, sized to read (about 1500 px tall)."""
    import pymupdf

    out = []
    with pymupdf.open(path) as doc:
        for n in _pages(pages, doc.page_count)[:MAX_PAGE_IMAGES]:
            page = doc[n - 1]
            zoom = min(3.0, 1500 / max(page.rect.height, 1))
            out.append((n, page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=80)))
    return out


def docx(path: str) -> str:
    """A Word document's paragraphs and tables, in order."""
    import docx as word

    document = word.Document(path)
    lines = []
    body = document.element.body
    for block in body.iterchildren():
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = "".join(t.text or "" for t in block.iter() if t.tag.endswith("}t")).strip()
            if text:
                lines.append(text)
        elif tag == "tbl":
            for row in block.iter():
                if row.tag.endswith("}tr"):
                    cells = ["".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t")).strip()
                             for cell in row.iter() if cell.tag.endswith("}tc")]
                    lines.append(" | ".join(cells))
            lines.append("")
    return _cut("\n".join(lines).strip())


def view_file(path: str, pages: str = ""):
    """Jarvis's view_file (the agents have their own, with the same viewer)."""
    from team import video

    try:
        return video.view_file(path, str(pages or ""))
    except ValueError as e:  # missing, or outside the folders Jarvis may use
        return str(e)


TOOLS = [{
    "name": "view_file",
    "description": "Open a file and see what's in it: a screenshot or photo (e.g. one the user just sent from their "
                   "phone, saved in Downloads\\From phone), frames from across a video, a PDF or Word document "
                   "(a scanned PDF shows as pictures of its pages), or a plain text file. Use it whenever the user "
                   "asks what's in a picture or file.",
    "input_schema": {"type": "object", "properties": {
        "path": {"type": "string"},
        "pages": {"type": "string", "description": "PDFs only: e.g. 2, 1-3 or 1,4 (default all)"}},
        "required": ["path"]},
}]
TOOL_MAP = {"view_file": view_file}


def text_of(path: str, pages: str = "") -> str | None:
    """A document's text with a short header, or a plain explanation of why it can't be read. None if `path`
    isn't a PDF or Word document."""
    name, lower = os.path.basename(path), path.lower()
    if lower.endswith(".doc"):
        return f"{name} is an old Word file (.doc), which I can't read: save it as .docx or PDF first."
    if not lower.endswith(DOCUMENT_EXTS):
        return None
    try:
        if lower.endswith(".pdf"):
            text, scanned, count = pdf(path, pages)
            if scanned:
                return (f"{name} ({count} page(s)) has little or no text: its pages are pictures (a scan or a "
                        "photo). Use view_file to look at them.")
            return f"{name} ({count} page(s)):\n\n{text}"
        return f"{name}:\n\n{docx(path) or '(no text)'}"
    except ValueError as e:
        return f"Couldn't read {name}: {e}."
    except Exception as e:
        return f"Couldn't read {name} ({type(e).__name__}: {e}). It may be damaged."
