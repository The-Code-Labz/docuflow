"""
mcp_server.py — MCP server for universal document parsing (Streamable HTTP transport)
Uses streamable-http instead of SSE to eliminate UUID session mismatch 404s.
Endpoint: http://<host>:<port>/mcp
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

_host = os.environ.get("MCP_HOST", "0.0.0.0")
_port = int(os.environ.get("MCP_PORT", 8766))
_supported_exts = ", ".join(sorted(FORMAT_MAP.keys()))

mcp = FastMCP(
    "doc-parser",
    host=_host,
    port=_port,
    instructions=(
        "Use this server to parse documents (PDF, EPUB, DOCX, TXT, MD, HTML) "
        "into structured Markdown and RAG-ready chunks. "
        "Prefer parse_document_url when you have a URL. "
        "Use parse_document_path for local files on the server filesystem — avoids base64 overhead entirely. "
        "Use parse_document_base64 when you have raw bytes (small files only — large files will be truncated). "
        "Use extract_text_url or extract_text_path for a fast raw text dump without chunking. "
        "Format is auto-detected from the URL/filename extension. "
        f"Supported extensions: {_supported_exts}"
    ),
)


async def _download(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0), follow_redirects=True) as client:
        r = await client.get(url, headers={"User-Agent": "DocParser-MCP/2.0"})
        r.raise_for_status()
        return r.content


def _ext_from_url(url: str) -> str:
    return Path(url.split("?")[0].split("/")[-1]).suffix.lstrip(".").lower() or "pdf"


def _title_from_url(url: str) -> str:
    name = Path(url.split("?")[0].split("/")[-1]).stem
    return name.replace("-", " ").replace("_", " ").title() or "Document"


def _title_from_path(path: str) -> str:
    name = Path(path).stem
    return name.replace("-", " ").replace("_", " ").title() or "Document"


def _result_to_dict(result) -> dict:
    return {
        "title": result.title,
        "markdown": result.markdown,
        "chunks": result.chunks,
        "sections": result.sections,
        "stats": asdict(result.stats),
    }


# ─── URL TOOLS ─────────────────────────────────────────────────────────────────

@mcp.tool()
async def parse_document_url(url: str, title: str = "", format: str = "") -> dict:
    """Parse any supported document from a URL into structured Markdown and RAG-ready chunks.
    Supported: PDF, EPUB, DOCX, TXT, MD, HTML. Format auto-detected from extension."""
    try:
        file_bytes = await _download(url)
    except Exception as e:
        return {"error": f"Failed to download document: {str(e)}"}
    ext = format or _ext_from_url(url)
    resolved_title = title or _title_from_url(url)
    try:
        result = await asyncio.to_thread(parse_document_bytes, file_bytes, ext, resolved_title)
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def extract_text_url(url: str, format: str = "") -> dict:
    """Fast raw text extraction — no structure detection, no chunking."""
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
    """Parse a document from URL and return chunks as JSONL — one JSON object per line."""
    try:
        file_bytes = await _download(url)
    except Exception as e:
        return json.dumps({"error": f"Failed to download: {str(e)}"})
    ext = format or _ext_from_url(url)
    resolved_title = title or _title_from_url(url)
    try:
        result = await asyncio.to_thread(parse_document_bytes, file_bytes, ext, resolved_title)
        return "\n".join(json.dumps(c, ensure_ascii=False) for c in result.chunks)
    except Exception as e:
        return json.dumps({"error": f"Parse failed: {str(e)}"})


# ─── LOCAL FILE PATH TOOLS ─────────────────────────────────────────────────────

@mcp.tool()
async def parse_document_path(path: str, title: str = "", format: str = "") -> dict:
    """Parse a document from a local filesystem path into structured Markdown and RAG-ready chunks.
    Use this instead of parse_document_base64 for large files — reads directly from disk,
    no base64 encoding/decoding overhead or truncation risk.
    Supported: PDF, EPUB, DOCX, TXT, MD, HTML. Format auto-detected from file extension."""
    p = Path(path)
    if not p.exists():
        return {"error": f"File not found: {path}"}
    if not p.is_file():
        return {"error": f"Path is not a file: {path}"}
    ext = format or p.suffix.lstrip(".").lower()
    if not ext:
        return {"error": "Could not determine file format. Pass format= explicitly (e.g. 'pdf')."}
    resolved_title = title or _title_from_path(path)
    try:
        file_bytes = await asyncio.to_thread(p.read_bytes)
    except Exception as e:
        return {"error": f"Failed to read file: {str(e)}"}
    try:
        result = await asyncio.to_thread(parse_document_bytes, file_bytes, ext, resolved_title)
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


@mcp.tool()
async def extract_text_path(path: str, format: str = "") -> dict:
    """Fast raw text extraction from a local filesystem path — no structure detection, no chunking.
    Use for large files where you only need the raw text content."""
    p = Path(path)
    if not p.exists():
        return {"error": f"File not found: {path}"}
    if not p.is_file():
        return {"error": f"Path is not a file: {path}"}
    ext = format or p.suffix.lstrip(".").lower()
    if not ext:
        return {"error": "Could not determine file format. Pass format= explicitly (e.g. 'pdf')."}
    try:
        file_bytes = await asyncio.to_thread(p.read_bytes)
    except Exception as e:
        return {"error": f"Failed to read file: {str(e)}"}
    try:
        return await asyncio.to_thread(extract_text_bytes, file_bytes, ext)
    except Exception as e:
        return {"error": f"Extraction failed: {str(e)}"}


# ─── BASE64 TOOLS ──────────────────────────────────────────────────────────────

@mcp.tool()
async def parse_document_base64(content_base64: str, filename: str = "document.pdf") -> dict:
    """Parse any supported document from base64-encoded bytes.
    NOTE: Only suitable for small files. Large files will be truncated in transit.
    Prefer parse_document_path for local files or parse_document_url for hosted files."""
    try:
        file_bytes = base64.b64decode(content_base64)
    except Exception as e:
        return {"error": f"Invalid base64 content: {str(e)}"}
    ext = Path(filename).suffix.lstrip(".").lower() or "pdf"
    title = Path(filename).stem.replace("-", " ").replace("_", " ").title()
    try:
        result = await asyncio.to_thread(parse_document_bytes, file_bytes, ext, title)
        return _result_to_dict(result)
    except Exception as e:
        return {"error": f"Parse failed: {str(e)}"}


# ─── ALIASES ───────────────────────────────────────────────────────────────────

@mcp.tool()
async def parse_pdf_url(url: str, title: str = "") -> dict:
    """[Alias] Parse a PDF from a URL. Use parse_document_url for all formats."""
    return await parse_document_url(url=url, title=title, format="pdf")


@mcp.tool()
async def parse_pdf_base64(content_base64: str, filename: str = "document.pdf") -> dict:
    """[Alias] Parse a PDF from base64. Use parse_document_base64 for all formats."""
    return await parse_document_base64(content_base64=content_base64, filename=filename)


if __name__ == "__main__":
    # streamable-http: stateless per-request — no session IDs, no UUID mismatches.
    # Endpoint: http://<host>:<port>/mcp
    mcp.run(transport="streamable-http")
