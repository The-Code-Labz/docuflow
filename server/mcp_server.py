"""
mcp_server.py — MCP server for universal document parsing (SSE transport)
──────────────────────────────────────────────────────────────────────────
Supports: PDF, EPUB, DOCX, TXT, MD, HTML

Tools exposed to agents:
    parse_document_url(url, title?, format?)    → markdown + chunks + stats
    parse_document_base64(b64, filename)        → markdown + chunks + stats
    extract_text_url(url, format?)              → raw text + stats
    get_chunks_jsonl(url, title?, format?)      → JSONL string for vector store

    # Backward-compatible aliases (PDF-specific names still work):
    parse_pdf_url(url, title?)                  → calls parse_document_url
    parse_pdf_base64(b64, filename)             → calls parse_document_base64

Run:
    python -m server.mcp_server

Add to MCP config:
    {
      "mcpServers": {
        "doc-parser": {
          "url": "http://<YOUR_SERVER_IP>:8766/sse"
        }
      }
    }
"""

import asyncio
import base64
import json
import sys
import os
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
from mcp.server.fastmcp import FastMCP

from server.parser import parse_document_bytes, extract_text_bytes, FORMAT_MAP


# ─── SERVER ────────────────────────────────────────────────────────────────────

_host = os.environ.get("MCP_HOST", "0.0.0.0")
_port = int(os.environ.get("MCP_PORT", 8766))

mcp = FastMCP(
    "doc-parser",
    host=_host,
    port=_port,
    instructions=(
        "Use this server to parse documents (PDF, EPUB, DOCX, TXT, MD, HTML) "
        "into structured Markdown and RAG-ready chunks. "
        "Prefer parse_document_url when you have a URL (Discord CDN, direct links). "
        "Use parse_document_base64 when you have raw bytes. "
        "Use extract_text_url for a fast raw text dump without structure detection. "
        "Format is auto-detected from the URL/filename extension. "
        f"Supported extensions: {\', \'.join(sorted(FORMAT_MAP.keys()))}"
    ),
)


# ─── HELPERS ───────────────────────────────────────────────────────────────────

async def _download(url: str) -> bytes:
    """Download a file from URL. Generous timeout for large files on slow connections."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(120.0),  # 30s was too tight for large PDFs / CDN
        follow_redirects=True,
    ) as client:
        r = await client.get(url, headers={"User-Agent": "DocParser-MCP/2.0"})
        r.raise_for_status()
        return r.content


def _ext_from_url(url: str) -> str:
    return Path(url.split("?")[0].split("/")[-1]).suffix.lstrip(".").lower() or "pdf"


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
async def parse_document_url(url: str, title: str = "", format: str = "") -> dict:
    """
    Parse any supported document from a URL into structured Markdown and RAG-ready chunks.

    Supported formats: PDF, EPUB, DOCX, TXT, MD, HTML
    Format is auto-detected from the URL extension — or pass `format` to override.

    Args:
        url:    Direct URL to the document
        title:  Document title (auto-derived from URL if empty)
        format: File extension override, e.g. "pdf", "epub", "docx", "html"

    Returns:
        title, markdown, chunks, sections, stats
    """
    try:
        file_bytes = await _download(url)
    except Exception as e:
        return {"error": f"Failed to download document: {str(e)}"}

    ext = format or _ext_from_url(url)
    resolved_title = title or _title_from_url(url)

    try:
        result = await asyncio.to_thread(
            parse_document_bytes, file_bytes, ext, resolved_title
        )
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def parse_document_base64(content_base64: str, filename: str = "document.pdf") -> dict:
    """
    Parse any supported document from base64-encoded bytes.

    Args:
        content_base64: Base64-encoded file bytes
        filename:       Original filename — used to detect format and derive title

    Returns: Same structure as parse_document_url
    """
    try:
        file_bytes = base64.b64decode(content_base64)
    except Exception as e:
        return {"error": f"Invalid base64 content: {str(e)}"}

    ext = Path(filename).suffix.lstrip(".").lower() or "pdf"
    title = Path(filename).stem.replace("-", " ").replace("_", " ").title()

    try:
        result = await asyncio.to_thread(
            parse_document_bytes, file_bytes, ext, title
        )
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def extract_text_url(url: str, format: str = "") -> dict:
    """
    Fast raw text extraction from a document URL — no structure detection, no chunking.

    Args:
        url:    Direct URL to the document
        format: File extension override (auto-detected if empty)

    Returns:
        text, format, characters, words, elapsed_sec, pages_total, pages_with_text
    """
    try:
        file_bytes = await _download(url)
    except Exception as e:
        return {"error": f"Failed to download document: {str(e)}"}

    ext = format or _ext_from_url(url)

    try:
        return await asyncio.to_thread(extract_text_bytes, file_bytes, ext)
    except Exception as e:
        return {"error": f"Extraction failed: {str(e)}"}


@mcp.tool()
async def get_chunks_jsonl(url: str, title: str = "", format: str = "") -> str:
    """
    Parse a document from URL and return chunks as JSONL — one JSON object per line.
    Perfect for piping directly into a vector store ingestion pipeline.

    Args:
        url:    Direct URL to the document
        title:  Document title (auto-derived if empty)
        format: File extension override (auto-detected from URL if empty)

    Returns: JSONL string (each line is a valid JSON chunk object)
    """
    try:
        file_bytes = await _download(url)
    except Exception as e:
        return json.dumps({"error": f"Failed to download: {str(e)}"})

    ext = format or _ext_from_url(url)
    resolved_title = title or _title_from_url(url)

    try:
        result = await asyncio.to_thread(
            parse_document_bytes, file_bytes, ext, resolved_title
        )
        return "\n".join(json.dumps(c, ensure_ascii=False) for c in result.chunks)
    except Exception as e:
        return json.dumps({"error": f"Parse failed: {str(e)}"})


# ─── BACKWARD-COMPAT ALIASES ────────────────────────────────────────────────────

@mcp.tool()
async def parse_pdf_url(url: str, title: str = "") -> dict:
    """[Alias] Parse a PDF from a URL. Use parse_document_url for all formats."""
    return await parse_document_url(url=url, title=title, format="pdf")


@mcp.tool()
async def parse_pdf_base64(content_base64: str, filename: str = "document.pdf") -> dict:
    """[Alias] Parse a PDF from base64. Use parse_document_base64 for all formats."""
    return await parse_document_base64(content_base64=content_base64, filename=filename)


# ─── ENTRYPOINT ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="sse")
