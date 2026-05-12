"""
api.py — FastAPI REST server for document parsing
───────────────────────────────────────────────────
Supports: PDF, EPUB, DOCX, TXT, MD, HTML

Endpoints:
    GET  /health
    GET  /formats               → list supported formats
    POST /parse                 → file upload → markdown + chunks + stats
    POST /parse/url             → JSON {url, title?, format?} → markdown + chunks + stats
    POST /extract               → file upload → raw text + stats
    POST /extract/url           → JSON {url, format?} → raw text + stats

Run:
    uvicorn server.api:app --host 0.0.0.0 --port 8765 --reload
"""

import sys
from pathlib import Path

# Ensure the project root is on sys.path so 'server' package is always resolvable,
# regardless of working directory or how uvicorn is invoked.
_project_root = str(Path(__file__).parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import httpx
from dataclasses import asdict

from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from server.parser import parse_document_bytes, extract_text_bytes, FORMAT_MAP


# ─── APP SETUP ─────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Document Parser API",
    description=(
        "Fast structured document → Markdown + RAG chunks. "
        "Supports PDF, EPUB, DOCX, TXT, MD, HTML."
    ),
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── HELPERS ───────────────────────────────────────────────────────────────────

def _ext_from_filename(filename: str) -> str:
    """Extract normalized extension from a filename."""
    return Path(filename.split("?")[0]).suffix.lstrip(".").lower()


def _title_from_filename(filename: str) -> str:
    """Derive a human-readable title from a filename."""
    name = Path(filename.split("?")[0]).stem
    return name.replace("-", " ").replace("_", " ").title() or "Document"


def _validate_format(ext: str) -> str:
    """Validate extension and raise 400 if unsupported."""
    if ext not in FORMAT_MAP:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported format: '{ext}'. "
                f"Supported: {', '.join(sorted(FORMAT_MAP.keys()))}"
            ),
        )
    return ext


async def _download_file(url: str) -> bytes:
    """Download a file from a URL. Raises HTTPException on failure."""
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": "DocParser/2.0"})
            r.raise_for_status()
            return r.content
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=400, detail=f"Download failed: {e.response.status_code}")
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Request failed: {str(e)}")


def _format_response(result) -> dict:
    return {
        "title":    result.title,
        "markdown": result.markdown,
        "chunks":   result.chunks,
        "sections": result.sections,
        "stats":    asdict(result.stats),
    }


# ─── MODELS ────────────────────────────────────────────────────────────────────

class ParseURLRequest(BaseModel):
    url: str
    title: str = ""
    format: str = ""   # Optional override. Auto-detected from URL if empty.


class ExtractURLRequest(BaseModel):
    url: str
    format: str = ""   # Optional override. Auto-detected from URL if empty.


# ─── ROUTES ────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "doc-parser", "version": "2.0.0"}


@app.get("/formats")
async def list_formats():
    """List all supported file formats."""
    return {
        "supported": sorted(FORMAT_MAP.keys()),
        "engines": {
            "fitz":      ["pdf", "epub", "xps"],
            "docx":      ["docx"],
            "markdown":  ["md", "markdown"],
            "plaintext": ["txt", "text"],
            "html":      ["html", "htm"],
        },
    }


@app.post("/parse")
async def parse_upload(file: UploadFile = File(...)):
    """
    Upload any supported document → returns structured Markdown + RAG-ready chunks.

    Supported: PDF, EPUB, DOCX, TXT, MD, HTML
    Format is auto-detected from the filename extension.
    """
    ext = _ext_from_filename(file.filename or "document.pdf")
    _validate_format(ext)

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    title = _title_from_filename(file.filename or "Document")

    try:
        result = parse_document_bytes(file_bytes, filetype=ext, title=title)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Parse failed: {str(e)}")

    return _format_response(result)


@app.post("/parse/url")
async def parse_url(req: ParseURLRequest):
    """
    Parse a document from a URL → returns structured Markdown + RAG-ready chunks.

    Accepts Discord CDN links, direct file URLs, etc.
    Format is auto-detected from URL extension, or pass `format` to override.
    """
    ext = req.format or _ext_from_filename(req.url)
    _validate_format(ext)

    file_bytes = await _download_file(req.url)
    title = req.title or _title_from_filename(req.url)

    try:
        result = parse_document_bytes(file_bytes, filetype=ext, title=title)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Parse failed: {str(e)}")

    return _format_response(result)


@app.post("/extract")
async def extract_upload(file: UploadFile = File(...)):
    """
    Upload a document → returns raw extracted text + basic stats.
    Faster than /parse — no structure detection or chunking.
    """
    ext = _ext_from_filename(file.filename or "document.pdf")
    _validate_format(ext)

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    try:
        return extract_text_bytes(file_bytes, filetype=ext)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")


@app.post("/extract/url")
async def extract_url(req: ExtractURLRequest):
    """
    Extract raw text from a document URL.
    Format is auto-detected from URL extension, or pass `format` to override.
    """
    ext = req.format or _ext_from_filename(req.url)
    _validate_format(ext)

    file_bytes = await _download_file(req.url)

    try:
        return extract_text_bytes(file_bytes, filetype=ext)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")
