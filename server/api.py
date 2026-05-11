"""
api.py — FastAPI REST server for PDF parsing
──────────────────────────────────────────────
Endpoints:
    GET  /health
    POST /parse          → file upload → markdown + chunks + stats
    POST /parse/url      → JSON {url, title?} → markdown + chunks + stats
    POST /extract        → file upload → raw text + stats
    POST /extract/url    → JSON {url} → raw text + stats

Run:
    uvicorn server.api:app --host 0.0.0.0 --port 8765 --reload
"""

import io
import httpx
from pathlib import Path
from dataclasses import asdict

from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl

from server.parser import parse_pdf_bytes, extract_text_bytes


# ─── APP SETUP ─────────────────────────────────────────────────────────────────

app = FastAPI(
    title="PDF Parser API",
    description="Fast structured PDF → Markdown + RAG chunks using PyMuPDF",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── HELPERS ───────────────────────────────────────────────────────────────────

async def _download_pdf(url: str) -> bytes:
    """Download a PDF from a URL. Raises HTTPException on failure."""
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": "PDF-Parser/1.0"})
            r.raise_for_status()
            content_type = r.headers.get("content-type", "")
            if "pdf" not in content_type and not url.lower().endswith(".pdf"):
                # Try anyway — many CDN links don't set content-type correctly
                pass
            return r.content
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=400, detail=f"Failed to download PDF: {e.response.status_code}")
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Request failed: {str(e)}")


def _title_from_url(url: str) -> str:
    """Extract a human-readable title from a URL."""
    name = Path(url.split("?")[0].split("/")[-1]).stem
    return name.replace("-", " ").replace("_", " ").title() or "Document"


# ─── MODELS ────────────────────────────────────────────────────────────────────

class ParseURLRequest(BaseModel):
    url: str
    title: str = ""


class ExtractURLRequest(BaseModel):
    url: str


# ─── ROUTES ────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "pdf-parser"}


@app.post("/parse")
async def parse_upload(file: UploadFile = File(...)):
    """
    Upload a PDF file → returns structured markdown + RAG-ready chunks.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="File must be a PDF")

    pdf_bytes = await file.read()
    if len(pdf_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty file")

    title = Path(file.filename).stem.replace("-", " ").replace("_", " ").title()

    try:
        result = parse_pdf_bytes(pdf_bytes, title)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Parse failed: {str(e)}")

    return {
        "title":    result.title,
        "markdown": result.markdown,
        "chunks":   result.chunks,
        "sections": result.sections,
        "stats":    asdict(result.stats),
    }


@app.post("/parse/url")
async def parse_url(req: ParseURLRequest):
    """
    Parse a PDF from a URL → returns structured markdown + RAG-ready chunks.
    Accepts Discord CDN links, direct PDF URLs, etc.
    """
    pdf_bytes = await _download_pdf(req.url)
    title = req.title or _title_from_url(req.url)

    try:
        result = parse_pdf_bytes(pdf_bytes, title)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Parse failed: {str(e)}")

    return {
        "title":    result.title,
        "markdown": result.markdown,
        "chunks":   result.chunks,
        "sections": result.sections,
        "stats":    asdict(result.stats),
    }


@app.post("/extract")
async def extract_upload(file: UploadFile = File(...)):
    """
    Upload a PDF → returns raw extracted text + basic stats.
    Faster than /parse — no structure detection.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="File must be a PDF")

    pdf_bytes = await file.read()

    try:
        result = extract_text_bytes(pdf_bytes)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")

    return result


@app.post("/extract/url")
async def extract_url(req: ExtractURLRequest):
    """
    Extract raw text from a PDF URL.
    """
    pdf_bytes = await _download_pdf(req.url)

    try:
        result = extract_text_bytes(pdf_bytes)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {str(e)}")

    return result
