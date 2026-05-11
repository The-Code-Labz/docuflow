"""
mcp_server.py — MCP server for PDF parsing (SSE transport)
────────────────────────────────────────────────────────────
Tools exposed to agents:
    parse_pdf_url(url, title?)      → markdown + chunks + stats
    parse_pdf_base64(b64, filename) → markdown + chunks + stats
    extract_text_url(url)           → raw text + stats
    get_chunks_jsonl(url, title?)   → JSONL string for vector store

Run:
    python -m server.mcp_server

Add to MCP config:
    {
      "mcpServers": {
        "pdf-parser": {
          "url": "http://<YOUR_SERVER_IP>:8766/sse"
        }
      }
    }
"""

import base64
import json
import sys
import os
from dataclasses import asdict
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
from mcp.server.fastmcp import FastMCP

from server.parser import parse_pdf_bytes, extract_text_bytes


# ─── SERVER ────────────────────────────────────────────────────────────────────

_host = os.environ.get("MCP_HOST", "0.0.0.0")
_port = int(os.environ.get("MCP_PORT", 8766))

mcp = FastMCP(
    "pdf-parser",
    host=_host,
    port=_port,
    instructions=(
        "Use this server to parse PDF documents into structured Markdown and "
        "RAG-ready chunks. Prefer parse_pdf_url when you have a URL (Discord CDN, "
        "direct links). Use parse_pdf_base64 when you have raw bytes. "
        "Use extract_text_url for a fast raw text dump without structure detection."
    ),
)


# ─── HELPERS ───────────────────────────────────────────────────────────────────

async def _download(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        r = await client.get(url, headers={"User-Agent": "PDF-Parser-MCP/1.0"})
        r.raise_for_status()
        return r.content


def _title_from_url(url: str) -> str:
    name = Path(url.split("?")[0].split("/")[-1]).stem
    return name.replace("-", " ").replace("_", " ").title() or "Document"


def _result_to_dict(result) -> dict:
    return {
        "title":    result.title,
        "markdown": result.markdown,
        "chunks":   result.chunks,
        "sections": result.sections,
        "stats":    asdict(result.stats),
    }


# ─── TOOLS ─────────────────────────────────────────────────────────────────────

@mcp.tool()
async def parse_pdf_url(url: str, title: str = "") -> dict:
    """
    Parse a PDF from a URL into structured Markdown and RAG-ready chunks.

    Works with:
    - Direct PDF URLs (https://example.com/book.pdf)
    - Discord CDN attachment links
    - Google Drive direct download links

    Returns:
    - title: Document title
    - markdown: Full structured markdown of the document
    - chunks: List of RAG-ready chunks [{id, section, content, markdown, word_count, page_start}]
    - sections: List of detected sections [{level, title, page_start}]
    - stats: {pages_total, pages_with_text, sections, chunks, total_words, elapsed_sec, pages_per_sec}
    """
    try:
        pdf_bytes = await _download(url)
    except Exception as e:
        return {"error": f"Failed to download PDF: {str(e)}"}

    resolved_title = title or _title_from_url(url)

    try:
        result = parse_pdf_bytes(pdf_bytes, resolved_title)
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def parse_pdf_base64(content_base64: str, filename: str = "document.pdf") -> dict:
    """
    Parse a PDF from base64-encoded content.

    Use this when you have raw PDF bytes (e.g., from a file read or API response).
    Encode the file bytes as base64 before passing.

    Args:
    - content_base64: Base64-encoded PDF bytes
    - filename: Original filename (used to derive the title)

    Returns: Same structure as parse_pdf_url
    """
    try:
        pdf_bytes = base64.b64decode(content_base64)
    except Exception as e:
        return {"error": f"Invalid base64 content: {str(e)}"}

    title = Path(filename).stem.replace("-", " ").replace("_", " ").title()

    try:
        result = parse_pdf_bytes(pdf_bytes, title)
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def extract_text_url(url: str) -> dict:
    """
    Fast raw text extraction from a PDF URL — no structure detection.

    Faster than parse_pdf_url. Use when you just need the text content
    without section headings or chunk formatting.

    Returns:
    - text: Full extracted text
    - pages_total: Total pages
    - pages_with_text: Pages containing text
    - characters: Total character count
    - words: Estimated word count
    - elapsed_sec: Extraction time
    """
    try:
        pdf_bytes = await _download(url)
    except Exception as e:
        return {"error": f"Failed to download PDF: {str(e)}"}

    try:
        return extract_text_bytes(pdf_bytes)
    except Exception as e:
        return {"error": f"Extraction failed: {str(e)}"}


@mcp.tool()
async def get_chunks_jsonl(url: str, title: str = "") -> str:
    """
    Parse a PDF from URL and return chunks as JSONL string — one JSON object per line.

    Perfect for piping directly into a vector store ingestion pipeline.

    Returns: JSONL string (each line is a valid JSON chunk object)
    """
    try:
        pdf_bytes = await _download(url)
    except Exception as e:
        return json.dumps({"error": f"Failed to download: {str(e)}"})

    resolved_title = title or _title_from_url(url)

    try:
        result = parse_pdf_bytes(pdf_bytes, resolved_title)
        return "\n".join(json.dumps(c, ensure_ascii=False) for c in result.chunks)
    except Exception as e:
        return json.dumps({"error": f"Parse failed: {str(e)}"})


# ─── ENTRYPOINT ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="sse")
