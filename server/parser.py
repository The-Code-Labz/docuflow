"""
parser.py — Universal document parsing module
───────────────────────────────────────────────
Supports: PDF, EPUB, DOCX, TXT, MD, HTML

Pure functions. No I/O. No CLI.
Importable by both FastAPI and MCP server.
"""

import fitz
import io
import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional


CHUNK_TARGET_WORDS  = 500
CHUNK_OVERLAP_WORDS = 50
MIN_HEADING_LENGTH  = 2
MAX_HEADING_LENGTH  = 120
H1_SIZE_RATIO       = 1.35
H2_SIZE_RATIO       = 1.15

FORMAT_MAP = {
    "pdf": "fitz", "epub": "fitz", "xps": "fitz",
    "docx": "docx",
    "txt": "plaintext", "text": "plaintext",
    "md": "markdown", "markdown": "markdown",
    "html": "html", "htm": "html",
}


@dataclass
class ParseStats:
    pages_total:     int
    pages_with_text: int
    sections:        int
    chunks:          int
    total_words:     int
    characters:      int
    elapsed_sec:     float
    pages_per_sec:   float
    format:          str = "pdf"


@dataclass
class ParseResult:
    title:    str
    markdown: str
    chunks:   list[dict]
    stats:    ParseStats
    sections: list[dict] = field(default_factory=list)


def _clean_text(text: str) -> str:
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    return text.strip()


def _detect_format(filetype: str):
    ext = filetype.lower().lstrip(".")
    if ext not in FORMAT_MAP:
        raise ValueError(f"Unsupported format: '{ext}'. Supported: {', '.join(FORMAT_MAP.keys())}")
    return FORMAT_MAP[ext], ext


def _sections_to_markdown(sections, title):
    lines = [f"# {title}", "", "---", ""]
    for s in sections:
        h = "#" * s["level"]
        lines.append(f"{h} {s['title']}")
        lines.append("")
        for p in s["content"]:
            if p.strip():
                lines.append(p.strip())
                lines.append("")
        lines.append("")
    return "\n".join(lines)


def _section_to_chunks(section, doc_title, chunk_id_start):
    words = " ".join(section["content"]).split()
    chunks, chunk_id, start = [], chunk_id_start, 0
    while start < len(words):
        end = min(start + CHUNK_TARGET_WORDS, len(words))
        cw = words[start:end]
        content = " ".join(cw)
        h = "#" * section["level"]
        chunks.append({
            "id": f"chunk_{chunk_id:05d}",
            "doc_title": doc_title,
            "section": section["title"],
            "level": section["level"],
            "content": content,
            "markdown": f"{h} {section['title']}\n\n{content}",
            "page_start": section.get("page_start", 1),
            "word_count": len(cw),
            "char_count": len(content),
        })
        chunk_id += 1
        start += CHUNK_TARGET_WORDS - CHUNK_OVERLAP_WORDS
    return chunks


def _sections_to_chunks(sections, doc_title):
    all_chunks, chunk_id = [], 0
    for s in sections:
        new = _section_to_chunks(s, doc_title, chunk_id)
        all_chunks.extend(new)
        chunk_id += len(new)
    return all_chunks


def _build_result(sections, title, fmt, pages_total, pages_with_text, t_start):
    markdown = _sections_to_markdown(sections, title)
    chunks = _sections_to_chunks(sections, title)
    elapsed = time.time() - t_start
    total_words = sum(c["word_count"] for c in chunks)
    stats = ParseStats(
        pages_total=pages_total, pages_with_text=pages_with_text,
        sections=len(sections), chunks=len(chunks), total_words=total_words,
        characters=len(markdown), elapsed_sec=round(elapsed, 3),
        pages_per_sec=round(pages_total / max(elapsed, 0.001), 1) if pages_total else 0.0,
        format=fmt,
    )
    return ParseResult(
        title=title, markdown=markdown, chunks=chunks, stats=stats,
        sections=[{k: v for k, v in s.items() if k != "content"} for s in sections],
    )


def _calibrate_fonts(doc):
    sizes = []
    for page in doc:
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
        for block in blocks:
            if block["type"] != 0: continue
            for line in block["lines"]:
                for span in line["spans"]:
                    if span["text"].strip():
                        sizes.append(round(span["size"], 1))
    if not sizes:
        return {"body": 11.0, "h1": 14.85, "h2": 12.65}
    size_counts = {}
    for s in sizes:
        size_counts[s] = size_counts.get(s, 0) + 1
    body = max(size_counts, key=size_counts.get)
    return {"body": body, "h1": body * H1_SIZE_RATIO, "h2": body * H2_SIZE_RATIO,
            "min": min(sizes), "max": max(sizes)}


def _classify_span(span, fonts):
    size, font, text = span["size"], span["font"].lower(), span["text"].strip()
    if not text or len(text) < MIN_HEADING_LENGTH: return "body"
    is_bold = "bold" in font or "black" in font or "heavy" in font
    if size >= fonts["h1"] and len(text) <= MAX_HEADING_LENGTH: return "h1"
    if size >= fonts["h2"] and len(text) <= MAX_HEADING_LENGTH: return "h2"
    if is_bold and len(text) <= MAX_HEADING_LENGTH and size > fonts["body"]: return "h3"
    return "body"


def _extract_fitz_structure(doc, fonts):
    sections = []
    current = {"level": 1, "title": "Introduction", "content": [], "page_start": 1}
    pages_with_text = 0
    for page_num, page in enumerate(doc, 1):
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
        page_has_text = False
        for block in blocks:
            if block["type"] != 0: continue
            block_lines, block_spans_info = [], []
            for line in block["lines"]:
                parts = []
                for span in line["spans"]:
                    text = _clean_text(span["text"])
                    if text:
                        level = _classify_span(span, fonts)
                        parts.append(text)
                        block_spans_info.append(level)
                        page_has_text = True
                if parts: block_lines.append(" ".join(parts))
            if not block_lines: continue
            block_text = " ".join(block_lines)
            lp = {"h1": 1, "h2": 2, "h3": 3, "body": 4}
            dominant = min(block_spans_info, key=lambda x: lp[x]) if block_spans_info else "body"
            if dominant in ("h1", "h2", "h3") and len(block_text) <= MAX_HEADING_LENGTH:
                if current["content"]: sections.append(current)
                current = {
                    "level": 1 if dominant == "h1" else (2 if dominant == "h2" else 3),
                    "title": block_text, "content": [], "page_start": page_num,
                }
            else:
                current["content"].append(block_text)
        if page_has_text: pages_with_text += 1
    if current["content"]: sections.append(current)
    return sections, pages_with_text


def _parse_fitz(content, filetype, title, t_start):
    doc = fitz.open(stream=content, filetype=filetype)
    pages_total = len(doc)
    fonts = _calibrate_fonts(doc)
    sections, pages_with_text = _extract_fitz_structure(doc, fonts)
    doc.close()
    return _build_result(sections, title, filetype, pages_total, pages_with_text, t_start)


def _parse_docx(content, title, t_start):
    try:
        from docx import Document
    except ImportError:
        raise RuntimeError("python-docx is required: pip install python-docx")
    doc = Document(io.BytesIO(content))
    sections = []
    current = {"level": 1, "title": title, "content": [], "page_start": 1}
    HEADING_MAP = {"Heading 1": 1, "Heading 2": 2, "Heading 3": 3,
                   "Heading 4": 3, "Title": 1, "Subtitle": 2}
    for para in doc.paragraphs:
        text = _clean_text(para.text)
        if not text: continue
        style_name = para.style.name if para.style else "Normal"
        level = HEADING_MAP.get(style_name)
        if level:
            if current["content"]: sections.append(current)
            current = {"level": level, "title": text, "content": [], "page_start": 1}
        else:
            current["content"].append(text)
    if current["content"]: sections.append(current)
    for table in doc.tables:
        cell_texts = []
        for row in table.rows:
            rt = " | ".join(_clean_text(c.text) for c in row.cells if c.text.strip())
            if rt: cell_texts.append(rt)
        if cell_texts and sections: sections[-1]["content"].extend(cell_texts)
    if not sections:
        all_text = [_clean_text(p.text) for p in doc.paragraphs if p.text.strip()]
        sections = [{"level": 1, "title": title, "content": all_text, "page_start": 1}]
    return _build_result(sections, title, "docx", 0, 0, t_start)


def _parse_markdown(content, title, t_start):
    text = content.decode("utf-8", errors="replace")
    lines = text.splitlines()
    sections = []
    current = {"level": 1, "title": title, "content": [], "page_start": 1}
    H1 = re.compile(r'^#\s+(.+)')
    H2 = re.compile(r'^##\s+(.+)')
    H3 = re.compile(r'^###\s+(.+)')
    CODE_FENCE = re.compile(r'^```')
    in_code = False
    for line in lines:
        if CODE_FENCE.match(line): in_code = not in_code
        if in_code: current["content"].append(line); continue
        m1, m2, m3 = H1.match(line), H2.match(line), H3.match(line)
        if m1:
            if current["content"]: sections.append(current)
            current = {"level": 1, "title": m1.group(1).strip(), "content": [], "page_start": 1}
        elif m2:
            if current["content"]: sections.append(current)
            current = {"level": 2, "title": m2.group(1).strip(), "content": [], "page_start": 1}
        elif m3:
            if current["content"]: sections.append(current)
            current = {"level": 3, "title": m3.group(1).strip(), "content": [], "page_start": 1}
        else:
            s = line.strip()
            if s: current["content"].append(s)
    if current["content"]: sections.append(current)
    if not sections:
        sections = [{"level": 1, "title": title,
                     "content": [l.strip() for l in lines if l.strip()], "page_start": 1}]
    return _build_result(sections, title, "md", 0, 0, t_start)


def _parse_plaintext(content, title, t_start):
    text = content.decode("utf-8", errors="replace")
    raw_paras = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]
    ALL_CAPS = re.compile(r'^[A-Z0-9\s\-:,\.\'\"]{3,60}$')
    sections = []
    current = {"level": 1, "title": title, "content": [], "page_start": 1}
    for para in raw_paras:
        clean = _clean_text(para)
        if not clean: continue
        if ALL_CAPS.match(clean) and len(clean) <= 60 and len(clean.split()) <= 8:
            if current["content"]: sections.append(current)
            current = {"level": 2, "title": clean.title(), "content": [], "page_start": 1}
        else:
            current["content"].append(clean)
    if current["content"]: sections.append(current)
    if not sections:
        sections = [{"level": 1, "title": title, "content": raw_paras, "page_start": 1}]
    return _build_result(sections, title, "txt", 0, 0, t_start)


def _parse_html(content, title, t_start):
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        raise RuntimeError("beautifulsoup4 is required: pip install beautifulsoup4 lxml")
    try:
        soup = BeautifulSoup(content, "lxml")
    except Exception:
        soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
        tag.decompose()
    if not title or title == "Document":
        pt = soup.find("title")
        if pt and pt.get_text(strip=True):
            title = _clean_text(pt.get_text(strip=True))
    HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 3, "h5": 3}
    BODY_TAGS = {"p", "li", "blockquote", "td", "th", "dt", "dd", "figcaption"}
    sections = []
    current = {"level": 1, "title": title, "content": [], "page_start": 1}
    body = soup.find("body") or soup
    for elem in body.find_all(list(HEADING_TAGS.keys()) + list(BODY_TAGS)):
        text = _clean_text(elem.get_text(" ", strip=True))
        if not text: continue
        if elem.name in HEADING_TAGS:
            if current["content"]: sections.append(current)
            current = {"level": HEADING_TAGS[elem.name], "title": text,
                       "content": [], "page_start": 1}
        else:
            current["content"].append(text)
    if current["content"]: sections.append(current)
    if not sections:
        all_text = _clean_text(soup.get_text(" ", strip=True))
        paras = [p.strip() for p in re.split(r'\s{3,}', all_text) if p.strip()]
        sections = [{"level": 1, "title": title, "content": paras, "page_start": 1}]
    return _build_result(sections, title, "html", 0, 0, t_start)


def parse_document_bytes(content: bytes, filetype: str, title: str = "") -> ParseResult:
    """Parse any supported document format from raw bytes."""
    if not title: title = "Document"
    t_start = time.time()
    engine, fmt = _detect_format(filetype)
    if engine == "fitz":       return _parse_fitz(content, fmt, title, t_start)
    elif engine == "docx":     return _parse_docx(content, title, t_start)
    elif engine == "markdown": return _parse_markdown(content, title, t_start)
    elif engine == "plaintext":return _parse_plaintext(content, title, t_start)
    elif engine == "html":     return _parse_html(content, title, t_start)
    else: raise ValueError(f"Unknown engine: {engine}")


def parse_pdf_bytes(pdf_bytes: bytes, title: str = "") -> ParseResult:
    """Backward-compatible alias for parse_document_bytes with filetype='pdf'."""
    return parse_document_bytes(pdf_bytes, filetype="pdf", title=title)


def extract_text_bytes(content: bytes, filetype: str = "pdf") -> dict:
    """Fast raw text extraction — no structure detection, no chunking."""
    t_start = time.time()
    engine, fmt = _detect_format(filetype)
    if engine == "fitz":
        doc = fitz.open(stream=content, filetype=fmt)
        pages_with_text, all_text = 0, []
        for page in doc:
            text = page.get_text()
            if text.strip():
                pages_with_text += 1
                all_text.append(text)
        full_text = "\n".join(all_text)
        elapsed = time.time() - t_start
        pages_total = len(doc)
        doc.close()
        return {"text": full_text, "format": fmt, "pages_total": pages_total,
                "pages_with_text": pages_with_text, "characters": len(full_text),
                "words": len(full_text.split()), "elapsed_sec": round(elapsed, 3)}
    else:
        result = parse_document_bytes(content, filetype, title="")
        full_text = "\n\n".join(" ".join(s.get("content", [])) for s in result.sections)
        elapsed = time.time() - t_start
        return {"text": full_text, "format": fmt, "characters": len(full_text),
                "words": len(full_text.split()), "elapsed_sec": round(elapsed, 3)}
