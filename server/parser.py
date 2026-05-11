"""
parser.py — Core PDF parsing module
────────────────────────────────────
Pure functions. No I/O. No CLI. Importable by both FastAPI and MCP server.

Usage:
    from server.parser import parse_pdf_bytes, ParseResult
"""

import fitz
import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional


# ─── CONFIG ────────────────────────────────────────────────────────────────────

CHUNK_TARGET_WORDS  = 500
CHUNK_OVERLAP_WORDS = 50
MIN_HEADING_LENGTH  = 2
MAX_HEADING_LENGTH  = 120
H1_SIZE_RATIO       = 1.35
H2_SIZE_RATIO       = 1.15


# ─── RESULT TYPES ──────────────────────────────────────────────────────────────

@dataclass
class ParseStats:
    pages_total:   int
    pages_with_text: int
    sections:      int
    chunks:        int
    total_words:   int
    characters:    int
    elapsed_sec:   float
    pages_per_sec: float


@dataclass
class ParseResult:
    title:    str
    markdown: str
    chunks:   list[dict]
    stats:    ParseStats
    sections: list[dict] = field(default_factory=list)


# ─── FONT CALIBRATION ──────────────────────────────────────────────────────────

def _calibrate_fonts(doc) -> dict:
    """Scan the entire document and build a font size profile."""
    sizes = []

    for page in doc:
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
        for block in blocks:
            if block["type"] != 0:
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    text = span["text"].strip()
                    if text:
                        sizes.append(round(span["size"], 1))

    if not sizes:
        return {"body": 11.0, "h1": 14.85, "h2": 12.65}

    size_counts: dict[float, int] = {}
    for s in sizes:
        size_counts[s] = size_counts.get(s, 0) + 1

    body_size = max(size_counts, key=size_counts.get)

    return {
        "body": body_size,
        "h1":   body_size * H1_SIZE_RATIO,
        "h2":   body_size * H2_SIZE_RATIO,
        "min":  min(sizes),
        "max":  max(sizes),
    }


# ─── STRUCTURE EXTRACTION ──────────────────────────────────────────────────────

def _classify_span(span: dict, fonts: dict) -> str:
    size = span["size"]
    font = span["font"].lower()
    text = span["text"].strip()

    if not text or len(text) < MIN_HEADING_LENGTH:
        return "body"

    is_bold = "bold" in font or "black" in font or "heavy" in font

    if size >= fonts["h1"] and len(text) <= MAX_HEADING_LENGTH:
        return "h1"
    if size >= fonts["h2"] and len(text) <= MAX_HEADING_LENGTH:
        return "h2"
    if is_bold and len(text) <= MAX_HEADING_LENGTH and size > fonts["body"]:
        return "h3"

    return "body"


def _clean_text(text: str) -> str:
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    return text.strip()


def _extract_structure(doc, fonts: dict) -> list[dict]:
    sections = []
    current = {"level": 1, "title": "Introduction", "content": [], "page_start": 1}
    pages_with_text = 0

    for page_num, page in enumerate(doc, 1):
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
        page_has_text = False

        for block in blocks:
            if block["type"] != 0:
                continue

            block_lines = []
            block_spans_info = []

            for line in block["lines"]:
                line_parts = []
                for span in line["spans"]:
                    text = _clean_text(span["text"])
                    if text:
                        level = _classify_span(span, fonts)
                        line_parts.append(text)
                        block_spans_info.append(level)
                        page_has_text = True

                if line_parts:
                    block_lines.append(" ".join(line_parts))

            if not block_lines:
                continue

            block_text = " ".join(block_lines)
            level_priority = {"h1": 1, "h2": 2, "h3": 3, "body": 4}
            dominant = min(block_spans_info, key=lambda x: level_priority[x]) if block_spans_info else "body"

            if dominant in ("h1", "h2", "h3") and len(block_text) <= MAX_HEADING_LENGTH:
                if current["content"]:
                    sections.append(current)
                current = {
                    "level":      1 if dominant == "h1" else (2 if dominant == "h2" else 3),
                    "title":      block_text,
                    "content":    [],
                    "page_start": page_num,
                }
            else:
                current["content"].append(block_text)

        if page_has_text:
            pages_with_text += 1

    if current["content"]:
        sections.append(current)

    return sections, pages_with_text


# ─── MARKDOWN ASSEMBLY ─────────────────────────────────────────────────────────

def _sections_to_markdown(sections: list[dict], title: str) -> str:
    lines = [f"# {title}", "", "---", ""]

    for section in sections:
        heading = "#" * section["level"]
        lines.append(f"{heading} {section['title']}")
        lines.append("")
        for para in section["content"]:
            if para.strip():
                lines.append(para.strip())
                lines.append("")
        lines.append("")

    return "\n".join(lines)


# ─── CHUNKING ──────────────────────────────────────────────────────────────────

def _section_to_chunks(section: dict, doc_title: str, chunk_id_start: int) -> list[dict]:
    words = " ".join(section["content"]).split()
    chunks = []
    chunk_id = chunk_id_start
    start = 0

    while start < len(words):
        end = min(start + CHUNK_TARGET_WORDS, len(words))
        chunk_words = words[start:end]
        content = " ".join(chunk_words)
        heading = "#" * section["level"]
        markdown = f"{heading} {section['title']}\n\n{content}"

        chunks.append({
            "id":         f"chunk_{chunk_id:05d}",
            "doc_title":  doc_title,
            "section":    section["title"],
            "level":      section["level"],
            "content":    content,
            "markdown":   markdown,
            "page_start": section["page_start"],
            "word_count": len(chunk_words),
            "char_count": len(content),
        })

        chunk_id += 1
        start += CHUNK_TARGET_WORDS - CHUNK_OVERLAP_WORDS

    return chunks


def _sections_to_chunks(sections: list[dict], doc_title: str) -> list[dict]:
    all_chunks = []
    chunk_id = 0
    for section in sections:
        new_chunks = _section_to_chunks(section, doc_title, chunk_id)
        all_chunks.extend(new_chunks)
        chunk_id += len(new_chunks)
    return all_chunks


# ─── PUBLIC API ────────────────────────────────────────────────────────────────

def parse_pdf_bytes(pdf_bytes: bytes, title: str = "") -> ParseResult:
    """
    Parse a PDF from raw bytes.
    Returns a ParseResult with markdown, chunks, stats, and sections.
    """
    t_start = time.time()

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    if not title:
        title = "Document"

    fonts = _calibrate_fonts(doc)
    sections, pages_with_text = _extract_structure(doc, fonts)
    markdown = _sections_to_markdown(sections, title)
    chunks = _sections_to_chunks(sections, title)

    elapsed = time.time() - t_start
    total_words = sum(c["word_count"] for c in chunks)

    stats = ParseStats(
        pages_total=len(doc),
        pages_with_text=pages_with_text,
        sections=len(sections),
        chunks=len(chunks),
        total_words=total_words,
        characters=len(markdown),
        elapsed_sec=round(elapsed, 3),
        pages_per_sec=round(len(doc) / max(elapsed, 0.001), 1),
    )

    doc.close()

    return ParseResult(
        title=title,
        markdown=markdown,
        chunks=chunks,
        stats=stats,
        sections=[{k: v for k, v in s.items() if k != "content"} for s in sections],
    )


def extract_text_bytes(pdf_bytes: bytes) -> dict:
    """
    Fast raw text extraction — no structure detection.
    Returns {text, pages_total, pages_with_text, characters, words, elapsed_sec}
    """
    t_start = time.time()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    pages_with_text = 0
    all_text = []

    for page in doc:
        text = page.get_text()
        if text.strip():
            pages_with_text += 1
            all_text.append(text)

    full_text = "\n".join(all_text)
    elapsed = time.time() - t_start
    doc.close()

    return {
        "text":             full_text,
        "pages_total":      len(doc),
        "pages_with_text":  pages_with_text,
        "characters":       len(full_text),
        "words":            len(full_text.split()),
        "elapsed_sec":      round(elapsed, 3),
    }
