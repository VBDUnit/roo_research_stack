#!/usr/bin/env python3
"""
webfetch v0.3 - MCP server for Roo Code / LM Studio.

ONE tool: fetch_url. Downloads a web resource using a real-browser TLS/HTTP
fingerprint (via primp). Detects content type from magic bytes and parses
accordingly:

v0.3 changes (vs v0.2):
  - HTML extraction now includes links (trafilatura include_links=True) so
    the LLM can navigate by calling fetch_url on URLs found in page text
  - Updated tool description with anti-cycle and navigation guidance

  - HTML            -> trafilatura (clean main-text)
  - PDF             -> pypdfium2 (page-by-page text)
  - DOCX            -> python-docx (paragraphs)
  - XLSX            -> openpyxl (sheets as CSV-like text)
  - text/markdown   -> as-is
  - binary (exe/apk/zip/ai/aep/mp4/etc) -> NOT parsed, returns metadata only
                                            with is_text_extractable=false

Encoding policy (intentional, do not change without thinking):
  - All extracted text is UTF-8 without BOM. JSON-RPC over stdio expects this.
  - Python source file itself is UTF-8 without BOM.
  - On Windows, the PowerShell installer (install.ps1) MUST be UTF-8 with BOM
    for Windows PowerShell 5.1 to handle Cyrillic correctly. That's a separate
    file, not this one.

Usage (stdio): python webfetch_tool.py
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import sys
from typing import Any
from urllib.parse import urlparse, unquote

import primp
import trafilatura
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

# Force stdout/stderr to UTF-8 on Windows. Without this, Python on Windows
# tries to encode logs as cp1251 and crashes on Cyrillic from web pages.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("webfetch")

server: Server = Server("webfetch")

# Browser fingerprints to try in order. Generic names work across primp versions.
IMPERSONATIONS = ["chrome", "edge", "safari"]


# ---------------------------------------------------------------------------
# Content type detection
# ---------------------------------------------------------------------------

def detect_content_type(body: bytes, content_type_header: str, url: str) -> str:
    """Detect content type from magic bytes, headers, and URL extension.

    Returns one of: html, pdf, docx, xlsx, text, markdown, json, binary
    """
    # Magic bytes — most reliable signal.
    if body.startswith(b"%PDF-"):
        return "pdf"
    if body.startswith(b"PK\x03\x04"):
        # ZIP-family. Could be docx, xlsx, pptx, jar, apk, or plain zip.
        # Sniff by URL extension first, then by internal layout if needed.
        path = urlparse(url).path.lower()
        if path.endswith(".docx"):
            return "docx"
        if path.endswith(".xlsx"):
            return "xlsx"
        if path.endswith(".pptx"):
            return "binary"   # not parsing pptx for now
        # Try to peek inside via zipfile to identify docx/xlsx without ext.
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    return "docx"
                if "xl/workbook.xml" in names:
                    return "xlsx"
        except Exception:
            pass
        return "binary"
    # Windows PE (exe/dll), Mach-O, ELF — definitely binary.
    if body.startswith((b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa")):
        return "binary"
    # JPEG/PNG/GIF/WebP/MP4/etc media — binary.
    media_magic = [
        b"\xff\xd8\xff",          # JPEG
        b"\x89PNG\r\n\x1a\n",     # PNG
        b"GIF8",                  # GIF
        b"RIFF",                  # WebP / WAV / AVI
        b"\x1aE\xdf\xa3",         # Matroska/WebM
        b"OggS",                  # Ogg
        b"ID3",                   # MP3
        b"ftyp",                  # MP4 family (offset 4 actually, but loose check)
    ]
    head = body[:16]
    for sig in media_magic:
        if sig in head:
            return "binary"

    # Now textual heuristics.
    # Check content-type header.
    ct = (content_type_header or "").lower()
    if "application/pdf" in ct:
        return "pdf"
    if "application/json" in ct:
        return "json"
    if "text/html" in ct or "application/xhtml" in ct:
        return "html"
    if "text/markdown" in ct or "text/x-markdown" in ct:
        return "markdown"

    # Try decoding as utf-8 to see if it's text at all.
    try:
        sample = body[:4096].decode("utf-8")
    except UnicodeDecodeError:
        try:
            sample = body[:4096].decode("latin-1")
        except UnicodeDecodeError:
            return "binary"

    stripped = sample.lstrip()
    if stripped.startswith("<!DOCTYPE") or stripped.startswith("<html") or "<body" in stripped.lower():
        return "html"
    if stripped.startswith("<?xml"):
        return "html"   # treat XML as html-ish for trafilatura
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"

    # URL-based fallback for markdown/txt.
    path = urlparse(url).path.lower()
    if path.endswith((".md", ".markdown")):
        return "markdown"
    if path.endswith(".txt"):
        return "text"
    if path.endswith(".json"):
        return "json"
    if path.endswith((".html", ".htm")):
        return "html"
    if path.endswith((".exe", ".msi", ".apk", ".ipa", ".dmg", ".zip", ".rar",
                      ".7z", ".iso", ".aep", ".ai", ".psd", ".indd", ".bin")):
        return "binary"

    # If we got here and it decoded as utf-8, treat as text.
    if len(sample) > 0:
        return "text"
    return "binary"


# ---------------------------------------------------------------------------
# Per-type extractors
# ---------------------------------------------------------------------------

def extract_html(body: bytes, max_length: int) -> tuple[str, dict, str]:
    """Returns (text, metadata, method)."""
    try:
        html = body.decode("utf-8")
    except UnicodeDecodeError:
        html = body.decode("latin-1", errors="replace")

    text = trafilatura.extract(
        html,
        include_comments=False,
        include_tables=True,
        include_links=True,
        favor_recall=True,
        with_metadata=False,
    ) or ""

    meta_obj = trafilatura.extract_metadata(html)
    meta = {}
    if meta_obj:
        meta = {
            "title": meta_obj.title,
            "author": meta_obj.author,
            "date": meta_obj.date,
            "sitename": meta_obj.sitename,
            "description": meta_obj.description,
        }
    return text, meta, "trafilatura"


def extract_pdf(body: bytes, max_length: int) -> tuple[str, dict, str]:
    """Returns (text, metadata, method)."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return "", {}, "pypdfium2-missing"

    try:
        pdf = pdfium.PdfDocument(body)
    except Exception as e:
        log.warning("pypdfium2 failed to open: %s", e)
        return "", {"error": f"pdf parse failed: {e}"}, "pypdfium2-error"

    parts: list[str] = []
    total_chars = 0
    pages_extracted = 0
    for i, page in enumerate(pdf):
        try:
            tp = page.get_textpage()
            page_text = tp.get_text_range()
            tp.close()
            page.close()
        except Exception as e:
            log.warning("page %d extract failed: %s", i, e)
            continue
        if page_text:
            parts.append(f"--- Page {i + 1} ---\n{page_text}")
            total_chars += len(page_text)
            pages_extracted += 1
        if total_chars >= max_length:
            break

    n_pages = len(pdf)
    pdf.close()

    text = "\n\n".join(parts)
    meta = {
        "title": None,         # pypdfium2 metadata is awkward; skip for now
        "author": None,
        "date": None,
        "sitename": None,
        "description": None,
        "page_count": n_pages,
        "pages_extracted": pages_extracted,
    }
    return text, meta, "pypdfium2"


def extract_docx(body: bytes, max_length: int) -> tuple[str, dict, str]:
    """Returns (text, metadata, method)."""
    try:
        import docx
    except ImportError:
        return "", {}, "python-docx-missing"

    try:
        doc = docx.Document(io.BytesIO(body))
    except Exception as e:
        log.warning("docx failed to open: %s", e)
        return "", {"error": f"docx parse failed: {e}"}, "python-docx-error"

    parts: list[str] = []
    for para in doc.paragraphs:
        if para.text:
            parts.append(para.text)
    # Also extract tables.
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))

    text = "\n".join(parts)

    # Core properties for metadata.
    cp = doc.core_properties
    meta = {
        "title": cp.title or None,
        "author": cp.author or None,
        "date": cp.modified.isoformat() if cp.modified else None,
        "sitename": None,
        "description": cp.subject or None,
    }
    return text, meta, "python-docx"


def extract_xlsx(body: bytes, max_length: int) -> tuple[str, dict, str]:
    """Returns (text, metadata, method)."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        return "", {}, "openpyxl-missing"

    try:
        wb = load_workbook(io.BytesIO(body), data_only=True, read_only=True)
    except Exception as e:
        log.warning("xlsx failed to open: %s", e)
        return "", {"error": f"xlsx parse failed: {e}"}, "openpyxl-error"

    parts: list[str] = []
    total_chars = 0
    for sheet in wb.worksheets:
        parts.append(f"--- Sheet: {sheet.title} ---")
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(cells):
                line = " | ".join(cells)
                parts.append(line)
                total_chars += len(line)
                if total_chars >= max_length:
                    break
        if total_chars >= max_length:
            break

    text = "\n".join(parts)
    meta = {
        "title": wb.properties.title or None,
        "author": wb.properties.creator or None,
        "date": wb.properties.modified.isoformat() if wb.properties.modified else None,
        "sitename": None,
        "description": wb.properties.description or None,
        "sheet_count": len(wb.worksheets),
    }
    wb.close()
    return text, meta, "openpyxl"


def extract_plain_text(body: bytes) -> tuple[str, dict, str]:
    """For text, markdown, json — return as is."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        text = body.decode("latin-1", errors="replace")
    return text, {}, "raw"


def filename_from_url(url: str) -> str | None:
    """Pull filename hint from URL path."""
    try:
        path = urlparse(url).path
        if path:
            name = unquote(path.rstrip("/").split("/")[-1])
            return name or None
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Main fetch logic
# ---------------------------------------------------------------------------

def _fetch_sync(url: str, timeout: int) -> tuple[int, bytes, str, dict]:
    """Try multiple browser fingerprints. Returns (status, body, used_fp, headers)."""
    last_status = 0
    last_body = b""
    last_headers: dict = {}
    for fp in IMPERSONATIONS:
        try:
            client = primp.Client(impersonate=fp, timeout=timeout, follow_redirects=True)
            resp = client.get(url)
            last_status = resp.status_code
            last_body = resp.content
            try:
                last_headers = dict(resp.headers) if hasattr(resp, "headers") else {}
            except Exception:
                last_headers = {}
            if 200 <= resp.status_code < 400:
                return resp.status_code, resp.content, fp, last_headers
            log.warning("fp=%s status=%d, trying next", fp, resp.status_code)
        except Exception as e:
            log.warning("fp=%s exception: %s", fp, e)
    return last_status, last_body, "all-failed", last_headers


async def _fetch(url: str, max_length: int, timeout: int) -> str:
    """Fetch and dispatch by content type. Returns JSON string."""
    log.info("fetch_url url=%r max_length=%d", url, max_length)

    if not url.startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https://")
    if not 1000 <= max_length <= 200000:
        raise ValueError("max_length must be 1000..200000")

    status, body, used_fp, headers = await asyncio.to_thread(_fetch_sync, url, timeout)
    body_size = len(body)

    if status == 0:
        return json.dumps({
            "ok": False,
            "error": "all browser fingerprints failed (network error / DNS / refused)",
            "url": url,
        }, ensure_ascii=False, indent=2)

    if status >= 400:
        return json.dumps({
            "ok": False,
            "error": f"HTTP {status} after trying all fingerprints",
            "url": url,
            "hint": "site may require JS rendering, has stricter anti-bot, or URL is wrong",
        }, ensure_ascii=False, indent=2)

    # Detect type.
    ct_header = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "content-type":
            ct_header = str(v)
            break
    content_type = detect_content_type(body, ct_header, url)
    fname = filename_from_url(url)

    # Dispatch.
    if content_type == "binary":
        # Don't try to parse. Return metadata only.
        result = {
            "ok": True,
            "url": url,
            "status": status,
            "fingerprint_used": used_fp,
            "content_type": "binary",
            "is_text_extractable": False,
            "metadata": {
                "filename": fname,
                "size_bytes": body_size,
                "content_type_header": ct_header or None,
            },
            "text": None,
            "extraction_method": "none",
            "note": (
                "Binary file (installer / archive / image / video / proprietary). "
                "URL is live (HTTP 200) — use this to confirm download links exist. "
                "Cannot extract readable text."
            ),
        }
        return json.dumps(result, ensure_ascii=False, indent=2)

    # Text-extractable types.
    if content_type == "html":
        text, meta, method = extract_html(body, max_length)
    elif content_type == "pdf":
        text, meta, method = extract_pdf(body, max_length)
    elif content_type == "docx":
        text, meta, method = extract_docx(body, max_length)
    elif content_type == "xlsx":
        text, meta, method = extract_xlsx(body, max_length)
    elif content_type in ("text", "markdown", "json"):
        text, meta, method = extract_plain_text(body)
    else:
        text, meta, method = "", {}, "unknown-type"

    # If extractor returned nothing useful, surface that honestly.
    if not text or len(text.strip()) < 50:
        return json.dumps({
            "ok": False,
            "error": "no extractable text content",
            "url": url,
            "status": status,
            "fingerprint_used": used_fp,
            "content_type": content_type,
            "is_text_extractable": False,
            "extraction_method": method,
            "hint": (
                "Page is dynamic (JS-rendered), or extractor couldn't parse it "
                "(scanned PDF without OCR, password-protected file, malformed). "
                "Try a different source."
            ),
            "html_size_bytes": body_size,
            "metadata": {"filename": fname, "size_bytes": body_size},
        }, ensure_ascii=False, indent=2)

    truncated = False
    if len(text) > max_length:
        text = text[:max_length] + "\n\n[...TRUNCATED — content is longer; raise max_length to get more]"
        truncated = True

    # Enrich metadata with filename and size always.
    meta.setdefault("filename", fname)
    meta.setdefault("size_bytes", body_size)

    result = {
        "ok": True,
        "url": url,
        "status": status,
        "fingerprint_used": used_fp,
        "content_type": content_type,
        "is_text_extractable": True,
        "metadata": meta,
        "text": text,
        "text_length": len(text),
        "extraction_method": method,
        "truncated": truncated,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Tool description (read by the LLM — be specific and accurate)
# ---------------------------------------------------------------------------

TOOL_DESCRIPTION = (
    "Download a web resource (page or file) and return its content. Uses a real-browser "
    "TLS/HTTP fingerprint that pierces most Cloudflare/HF anti-bot setups. "
    "\n\n"
    "CONTENT TYPES: Detects from magic bytes and extracts text from: "
    "HTML (clean main-text + LINKS, via trafilatura), PDF (pypdfium2), DOCX (python-docx), "
    "XLSX (openpyxl), plain text/markdown/json (raw). "
    "\n\n"
    "FOR BINARY FILES (installers .exe/.msi/.apk/.dmg, archives .zip/.rar/.7z, images, "
    "video, audio, proprietary formats .aep/.ai/.psd, etc) the tool does NOT attempt "
    "text extraction. It returns content_type='binary', is_text_extractable=false, "
    "text=null, but ok=true with status=200 — meaning the URL is LIVE and you can "
    "confirm the download link works. Use this for 'find me a downloadable X' tasks. "
    "\n\n"
    "NAVIGATION VIA LINKS: HTML extraction now includes anchor links in the text. "
    "When you see a URL in the returned text that looks relevant to your goal "
    "(e.g. a category page, a 'View all', a linked article), you can call fetch_url on it "
    "to navigate deeper. This is how you explore a site without a click-capable browser. "
    "\n\n"
    "RETURNS JSON: ok (bool), url, status (HTTP code), content_type (html/pdf/docx/"
    "xlsx/text/markdown/json/binary), is_text_extractable (bool), metadata "
    "(title/author/date/sitename/filename/size_bytes — fields populated depend on "
    "type), text (extracted content, null for binary), text_length, extraction_method, "
    "truncated. "
    "\n\n"
    "ANTI-CYCLE DISCIPLINE: "
    "If ok=false, READ the hint field and change strategy — don't try URL variants of the same site. "
    "HTTP 401/403 = anti-bot, the site blocks scraping. DO NOT retry the URL with different params — "
    "find an alternative source (different site reporting same info, archive.org/Wayback copy, or "
    "tell the user the site can't be accessed). HTTP 404 = wrong URL, search for a fresh one. "
    "'no extractable text content' = page needs JS rendering, move on. "
    "After 2 consecutive failures fetching from the same domain, STOP trying that domain — "
    "either pivot to alternatives or report what you have."
)


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="fetch_url",
            description=TOOL_DESCRIPTION,
            inputSchema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Full URL starting with http:// or https://. "
                                       "Can point to a web page OR a direct file link "
                                       "(.pdf, .docx, .xlsx, .exe, .apk, etc).",
                    },
                    "max_length": {
                        "type": "integer",
                        "description": (
                            "Max characters of extracted text to return. Default 50000 "
                            "(~12K tokens, fits any article or short doc). Range 1000-200000. "
                            "Has no effect on binary files (those don't extract text)."
                        ),
                        "minimum": 1000,
                        "maximum": 200000,
                        "default": 50000,
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Request timeout in seconds. Default 20.",
                        "minimum": 5,
                        "maximum": 60,
                        "default": 20,
                    },
                },
                "required": ["url"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    if name != "fetch_url":
        return [TextContent(type="text", text=f"ERROR: unknown tool {name!r}")]
    try:
        text = await _fetch(
            url=arguments["url"],
            max_length=arguments.get("max_length", 50000),
            timeout=arguments.get("timeout", 20),
        )
        return [TextContent(type="text", text=text)]
    except Exception as e:
        log.exception("fetch failed")
        return [TextContent(type="text", text=f"ERROR: {e!s}")]


async def main() -> None:
    log.info("starting webfetch MCP v0.3 (stdio)")
    async with stdio_server() as (read, write):
        await server.run(
            read,
            write,
            InitializationOptions(
                server_name="webfetch",
                server_version="0.3.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
