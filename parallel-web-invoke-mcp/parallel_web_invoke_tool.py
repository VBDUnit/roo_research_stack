#!/usr/bin/env python3
"""
parallel_web_invoke - universal parallel web tool for Roo Code / LM Studio.

Part of Roo Research Stack v11.

Provides ONE tool: fetch. Takes an array of typed items (search-queries OR
direct URLs), processes them in parallel, returns structured markdown.

Encapsulates the internet for the model:
  - The model only sees {type:'search'/'url'} -> content.
  - Caching, compression, retries — all internal. Not exposed in the
    tool's output or description.
  - If the combined payload would exceed ~30K tokens, the tool internally
    reduces less-important content (4-phase cascade: batch-compress,
    per-item compress, truncate, drop). The output is guaranteed to fit
    under the limit.
  - Pages are cached internally; repeated fetches within the TTL are
    served from disk. The model does not know about this cache and does
    not access it directly.

Tool-call format reminders (v11):
  - Appends a short praise/disappointment line at the tail of the output
    with configurable probability (default 30%). Counters the tendency of
    thinking models (Qwen3.6, Kimi-K2-Thinking) to drift into XML-style
    <tool_call> blocks inside the thinking block, which Roo's native parser
    silently ignores. Two banks of 10 randomized phrases each; the "sad"
    bank explicitly separates "format was fine" from "result is bad" so
    the model doesn't associate fetch failures with its call format.
  - Set PARALLEL_WEB_INVOKE_REMIND_FORMAT=0 to disable entirely.

Hard structural constraints (enforced in code, not prompts):
  - Max 5 items per call (constructive ceiling).
  - Max 10 URLs followed per search-item.
  - Global concurrent-HTTP semaphore (default 10).
  - URL deduplication via content hash + freshness check (1-hour TTL).
  - Cache lives in OS temp dir (internal implementation detail).

Configuration (env vars, all optional):
  PARALLEL_WEB_SUMMARY_THRESHOLD_TOKENS    default 30000
  PARALLEL_WEB_MAX_HTTP_CONCURRENCY        default 10
  PARALLEL_WEB_LMSTUDIO_ENDPOINT           default http://localhost:1234/v1
  PARALLEL_WEB_CACHE_TTL_SECONDS           default 3600
  PARALLEL_WEB_INVOKE_SOUNDS               default 1 (set 0 to disable beeps)
  PARALLEL_WEB_INVOKE_REMIND_FORMAT        default 1 (set 0 to disable format reminders)
  PARALLEL_WEB_INVOKE_REMIND_PROBABILITY   default 0.3 (per-call chance of a reminder)
  PARALLEL_WEB_HTTP_TIMEOUT_SECONDS        default 15.0
  PARALLEL_WEB_INVOKE_SOUNDS               default 1 (set 0 to disable beeps)
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import random
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, unquote

import httpx
import primp
import trafilatura
from ddgs import DDGS
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    CallToolRequestParams,
    TextContent,
    Tool,
)

# Force stdout/stderr to UTF-8 on Windows.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("parallel_web_invoke")

# ---------------------------------------------------------------------------
# Debug logging (v13)
# ---------------------------------------------------------------------------
# Roo's MCP "Output / Logs" panel sometimes shows 0 records for stderr from
# MCP servers (cause unclear: pipe buffering, log handler filtering, or
# something on Roo's side). To diagnose cascade compression issues we add
# a direct file-append logger that writes next to the script. No reliance
# on Python's logging framework which might be silenced.
#
# Set PARALLEL_WEB_DEBUG_LOG=0 to disable. ON by default in v13.

DEBUG_LOG_PATH = Path(__file__).parent / "parallel_web_invoke_debug.log"
DEBUG_LOG_ENABLED = os.getenv("PARALLEL_WEB_DEBUG_LOG", "1") != "0"


def dlog(msg: str) -> None:
    """Direct file-append logger. Bypasses all stdlib logging machinery.

    Used to diagnose cascade compression behavior when normal log handlers
    are silenced by Roo / MCP / VSCode pipe configuration. Each call:
    - timestamps the message
    - appends one line to parallel_web_invoke_debug.log
    - flushes immediately (we may crash right after this)
    Errors during logging are silenced — never let logging break the tool.
    """
    if not DEBUG_LOG_ENABLED:
        return
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
            f.flush()
    except Exception:
        pass


# Mark start of new tool process for log readers
dlog("=" * 80)
dlog("MCP server starting (parallel_web_invoke v13)")
dlog("=" * 80)

server: Server = Server("parallel_web_invoke")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SUMMARY_THRESHOLD_TOKENS = int(os.getenv("PARALLEL_WEB_SUMMARY_THRESHOLD_TOKENS", "30000"))
MAX_HTTP_CONCURRENCY = int(os.getenv("PARALLEL_WEB_MAX_HTTP_CONCURRENCY", "10"))
LMSTUDIO_ENDPOINT = os.getenv("PARALLEL_WEB_LMSTUDIO_ENDPOINT", "http://localhost:1234/v1")
CACHE_TTL_SECONDS = int(os.getenv("PARALLEL_WEB_CACHE_TTL_SECONDS", "3600"))
SOUNDS_ENABLED = os.getenv("PARALLEL_WEB_INVOKE_SOUNDS", "1") != "0"

# Tool call format reminders. The tool appends a short praise/disappointment
# line in the tail of its output with the configured probability, to keep
# the model anchored to native JSON tool-call format (Qwen and similar
# thinking models sometimes drift into XML <tool_call> blocks inside the
# thinking block, which Roo's native parser silently ignores). See PRAISE_LINES
# and SAD_LINES below. Set FORMAT_REMIND_ENABLED=0 to turn the feature off
# entirely if the underlying Qwen/LM Studio/Roo combo gets fixed upstream.
FORMAT_REMIND_ENABLED = os.getenv("PARALLEL_WEB_INVOKE_REMIND_FORMAT", "1") != "0"
FORMAT_REMIND_PROBABILITY = float(
    os.getenv("PARALLEL_WEB_INVOKE_REMIND_PROBABILITY", "0.3")
)

# Hard ceilings (NOT configurable - structural constraints)
MAX_ITEMS_PER_CALL = 5
MAX_URLS_PER_SEARCH = 10  # for search items: number of result entries returned
DDG_REDIRECT_MAX_DEPTH = 3
HTTP_TIMEOUT_SECONDS = float(os.getenv("PARALLEL_WEB_HTTP_TIMEOUT_SECONDS", "15.0"))
LMSTUDIO_TIMEOUT_SECONDS = 3600.0  # 1 HOUR — compressor pass can take a while on big batches
RAW_CONTENT_HARD_LIMIT_TOKENS = 110_000  # leave room for prompt + thinking + answer in 128K ctx
COMPRESSOR_MAX_OUTPUT_TOKENS = 8000  # how much room we give the compressor to produce its JSON

# ---------------------------------------------------------------------------
# Cascade compression limits
# Каскад сжатия: гарантия что один вызов тула никогда не вернёт больше
# OUTPUT_HARD_LIMIT токенов. Подзадача может сделать N вызовов и
# накопить N * OUTPUT_HARD_LIMIT, но один вызов — не больше лимита.
# ---------------------------------------------------------------------------
OUTPUT_HARD_LIMIT = 30_000           # максимум токенов в финальном markdown
COMPRESSOR_MAX_ITERATIONS = 5        # попыток у Фазы 1 (батч-сжатие)
TRUNCATE_KEEP_RATIO = 0.3            # 30% от начала + 30% от конца при обрезке
MAX_TRUNCATE_PASSES = 2              # проходов Фазы 2 (обрезка)

# Cache directory in OS temp - no path config needed
CACHE_ROOT = Path(tempfile.gettempdir()) / "parallel_web_invoke_cache"
CACHE_ROOT.mkdir(parents=True, exist_ok=True)

log.info("=" * 60)
log.info("parallel_web_invoke v0.1 starting")
log.info("  cache dir:           %s", CACHE_ROOT)
log.info("  summary threshold:   %d tokens", SUMMARY_THRESHOLD_TOKENS)
log.info("  http concurrency:    %d", MAX_HTTP_CONCURRENCY)
log.info("  lmstudio endpoint:   %s", LMSTUDIO_ENDPOINT)
log.info("  cache ttl:           %d sec", CACHE_TTL_SECONDS)
log.info("  http per-fetch:      %.1f sec", HTTP_TIMEOUT_SECONDS)
log.info("  sounds:              %s", "ON" if SOUNDS_ENABLED else "OFF")
log.info("=" * 60)


# ---------------------------------------------------------------------------
# Sound feedback (Windows-only, harmless no-op elsewhere)
# ---------------------------------------------------------------------------

def _beep_async(freq: int, dur_ms: int) -> None:
    """Play a beep without blocking. Windows-only; no-op on other OS."""
    if not SOUNDS_ENABLED:
        return
    if sys.platform != "win32":
        return
    try:
        import winsound
        threading.Thread(
            target=lambda: winsound.Beep(freq, dur_ms),
            daemon=True,
        ).start()
    except Exception:
        # never let beep failure break the tool
        pass


def beep_summary_start_big() -> None:
    """Big page is being summarized - long operation incoming."""
    _beep_async(600, 150)


def beep_summary_done() -> None:
    """One summary finished."""
    _beep_async(1000, 100)


def beep_fetch_all_done() -> None:
    """Whole parallel_web_invoke call finished successfully."""
    _beep_async(1200, 100)


def beep_fetch_error() -> None:
    """Something went wrong with an item."""
    _beep_async(300, 200)
    time.sleep(0.05)
    _beep_async(300, 200)


# ---------------------------------------------------------------------------
# Token estimator (per UPGRADE-PLAN Решение 8)
# ---------------------------------------------------------------------------

def _char_group(c: str) -> str:
    """Classify char into one of: ru, en, num, space, punct."""
    if "а" <= c.lower() <= "я" or c in "ёЁ":
        return "ru"
    if "a" <= c.lower() <= "z":
        return "en"
    if c.isdigit():
        return "num"
    if c.isspace():
        return "space"
    return "punct"


def _group_cost(group: str, n: int) -> int:
    """Tokens for a run of `n` chars in the given group."""
    if group == "ru":
        return max(1, n // 2)
    if group == "en":
        return max(1, n // 4)
    if group == "num":
        return max(1, n // 3)
    if group == "punct":
        return n
    return 0  # space


def estimate_tokens(text: str) -> int:
    """Estimate token count by char-group runs.

    Empirically gives a 10-20% overestimate vs the real Qwen tokenizer.
    That's the right direction for our purposes - better to over-summarize
    than to overflow the context window.
    """
    if not text:
        return 0
    tokens = 0
    buf_len = 0
    buf_group: str | None = None
    for c in text:
        g = _char_group(c)
        if g == buf_group:
            buf_len += 1
        else:
            if buf_group is not None:
                tokens += _group_cost(buf_group, buf_len)
            buf_group = g
            buf_len = 1
    if buf_group is not None:
        tokens += _group_cost(buf_group, buf_len)
    return tokens


def truncate_at_gills(text: str, max_tokens: int) -> tuple[str, bool, int]:
    """Trim middle of a too-long text, keeping start + end with marker.

    Returns: (trimmed_text, was_trimmed, original_token_estimate).
    """
    original_tokens = estimate_tokens(text)
    if original_tokens <= max_tokens:
        return text, False, original_tokens

    # Keep 60% from start, 40% from end. Char-based, roughly proportional.
    # We pick chars proportional to tokens budget vs original.
    keep_ratio = max_tokens / original_tokens
    keep_chars = int(len(text) * keep_ratio)
    head_chars = int(keep_chars * 0.6)
    tail_chars = keep_chars - head_chars
    omitted_chars = len(text) - keep_chars
    omitted_tokens_est = original_tokens - max_tokens

    head = text[:head_chars]
    tail = text[-tail_chars:] if tail_chars > 0 else ""
    marker = (
        f"\n\n[... omitted ~{omitted_tokens_est} tokens "
        f"({omitted_chars} chars) from middle - original was "
        f"{original_tokens} tokens, trimmed to fit context window ...]\n\n"
    )
    return head + marker + tail, True, original_tokens
# ---------------------------------------------------------------------------
# Cache management
# ---------------------------------------------------------------------------

def url_hash(url: str) -> str:
    """Stable hash of a URL for cache filename."""
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def cache_path_for_url(url: str) -> Path:
    """Where this URL's raw content lives in the cache."""
    return CACHE_ROOT / f"{url_hash(url)}.md"


def cache_meta_path(cache_file: Path) -> Path:
    """Sidecar JSON with metadata (url, timestamp, source)."""
    return cache_file.with_suffix(".meta.json")


def read_cache(url: str) -> tuple[str | None, dict | None]:
    """Return (content, meta) if cache hit AND fresh. Else (None, None)."""
    cache_file = cache_path_for_url(url)
    meta_file = cache_meta_path(cache_file)
    if not cache_file.exists() or not meta_file.exists():
        return None, None
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    fetched_at = meta.get("fetched_at", 0)
    if time.time() - fetched_at > CACHE_TTL_SECONDS:
        log.info("cache stale for %s (age %d sec > ttl %d)",
                 url, int(time.time() - fetched_at), CACHE_TTL_SECONDS)
        return None, None
    try:
        content = cache_file.read_text(encoding="utf-8")
    except Exception:
        return None, None
    log.info("cache HIT for %s (age %d sec)", url, int(time.time() - fetched_at))
    return content, meta


def write_cache(url: str, content: str, source_kind: str) -> Path:
    """Save raw content + metadata. Returns path to the cache file."""
    cache_file = cache_path_for_url(url)
    meta_file = cache_meta_path(cache_file)
    try:
        cache_file.write_text(content, encoding="utf-8")
        meta = {
            "url": url,
            "fetched_at": time.time(),
            "source": source_kind,
            "size_chars": len(content),
            "size_tokens_est": estimate_tokens(content),
        }
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log.warning("failed to write cache for %s: %s", url, e)
    return cache_file


# ---------------------------------------------------------------------------
# DDG search with hygiene
# ---------------------------------------------------------------------------

DDG_REDIRECT_HOSTS = {
    "duckduckgo.com",
    "links.duckduckgo.com",
    "duckduckgo-static.com",
}

# Domains that are almost always low-value for research: social aggregators,
# image boards, video reactions. We don't drop them silently - we annotate
# them in the result so the model can decide.
LOW_VALUE_HOSTS = {
    "pinterest.com", "pinterest.ru", "www.pinterest.com",
    "tiktok.com", "www.tiktok.com",
    "facebook.com", "www.facebook.com",
    "twitter.com", "x.com",
    "translate.google.com", "translate.yandex.ru",
}


def is_real_ddg_result(item: dict) -> tuple[bool, str | None]:
    """Filter DDG ad-bait and empty stubs. Returns (keep, reason_if_dropped)."""
    url = (item.get("href") or "").strip()
    title = (item.get("title") or "").strip()
    body = (item.get("body") or "").strip()
    if not url or not title:
        return False, "empty url or title"
    if len(title) < 3 and len(body) < 10:
        return False, "empty stub"
    try:
        host = urlparse(url).netloc.lower()
        if any(host.endswith(d) for d in DDG_REDIRECT_HOSTS):
            return False, "DDG-internal redirect/ad URL"
        path = urlparse(url).path
        if path.startswith(("/y.js", "/l/", "/aclick")):
            return False, "DDG ad redirect path"
    except Exception:
        return False, "unparseable url"
    return True, None


def is_low_value_host(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
        return any(host == d or host.endswith("." + d) for d in LOW_VALUE_HOSTS)
    except Exception:
        return False


def ddg_search(query: str, max_results: int = MAX_URLS_PER_SEARCH) -> tuple[list[dict], list[str]]:
    """Run a DDG search. Returns (clean_results, warnings).

    Synchronous wrapper around DDGS - it's a sync library.
    Each result dict has: title, body, href, low_value (bool annotation).
    """
    warnings: list[str] = []
    if "site:" in query:
        warnings.append("query uses 'site:' operator - DDG often silently drops it")
    try:
        with DDGS() as ddgs:
            raw = list(ddgs.text(query, max_results=max_results * 2))
    except Exception as e:
        log.warning("DDG search failed for %r: %s", query, e)
        return [], [f"DDG raised: {e}"]

    if not raw:
        warnings.append("DDG returned zero results - possible rate limit or bad query")
        return [], warnings

    dropped_reasons: dict[str, int] = {}
    clean: list[dict] = []
    for item in raw:
        keep, reason = is_real_ddg_result(item)
        if not keep:
            dropped_reasons[reason or "unknown"] = dropped_reasons.get(reason or "unknown", 0) + 1
            continue
        item["low_value"] = is_low_value_host(item.get("href", ""))
        clean.append(item)
        if len(clean) >= max_results:
            break

    if dropped_reasons:
        warnings.append(
            "dropped "
            + ", ".join(f"{n} {r}" for r, n in dropped_reasons.items())
        )
    if not clean:
        warnings.append("all results were filtered out as junk")

    return clean, warnings


def resolve_ddg_redirect(url: str, depth: int = 0) -> tuple[str, list[str]]:
    """If url is a DDG redirect like /l/?uddg=..., unwrap it. Bounded depth.

    Returns (real_url, notes).
    """
    notes: list[str] = []
    current = url
    for _ in range(DDG_REDIRECT_MAX_DEPTH):
        try:
            parsed = urlparse(current)
            host = parsed.netloc.lower()
            if not any(host.endswith(d) for d in DDG_REDIRECT_HOSTS):
                return current, notes
            # Look for uddg= parameter
            from urllib.parse import parse_qs
            qs = parse_qs(parsed.query)
            if "uddg" in qs and qs["uddg"]:
                current = unquote(qs["uddg"][0])
                notes.append(f"unwrapped DDG redirect -> {current}")
                continue
            # Couldn't find redirect target
            return current, notes
        except Exception as e:
            notes.append(f"redirect unwrap failed: {e}")
            return current, notes
    notes.append(f"redirect recursion limit ({DDG_REDIRECT_MAX_DEPTH}) hit - giving up")
    return current, notes


# ---------------------------------------------------------------------------
# Content type detection + extraction
# ---------------------------------------------------------------------------

def detect_content_type(body: bytes, ct_header: str, url: str) -> str:
    """Returns one of: html, pdf, docx, xlsx, text, markdown, json, binary."""
    if body.startswith(b"%PDF-"):
        return "pdf"
    if body.startswith(b"PK\x03\x04"):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                names = z.namelist()
                if any(n.startswith("word/") for n in names):
                    return "docx"
                if any(n.startswith("xl/") for n in names):
                    return "xlsx"
        except Exception:
            pass
        return "binary"

    ct = (ct_header or "").lower()
    if "application/pdf" in ct:
        return "pdf"
    if "wordprocessingml" in ct or "officedocument.wordprocessing" in ct:
        return "docx"
    if "spreadsheetml" in ct or "officedocument.spreadsheet" in ct:
        return "xlsx"
    if "application/json" in ct:
        return "json"
    if "text/html" in ct or "application/xhtml" in ct or "application/xml" in ct or "text/xml" in ct:
        return "html"
    if "text/markdown" in ct:
        return "markdown"

    # Heuristic on body
    head = body[:2048]
    if b"<html" in head.lower() or b"<!doctype html" in head.lower():
        return "html"

    # Try as text
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        pass
    return "binary"


def extract_html(body: bytes, url: str) -> tuple[str, str]:
    """HTML -> markdown via trafilatura. Returns (text, method)."""
    try:
        html = body.decode("utf-8", errors="replace")
    except Exception:
        return "", "decode-failed"
    text = trafilatura.extract(
        html,
        include_links=True,
        include_tables=True,
        include_formatting=False,
        favor_recall=True,
        url=url,
    )
    if not text:
        return "", "trafilatura-empty"
    return text, "trafilatura"


def extract_pdf(body: bytes) -> tuple[str, str]:
    """PDF -> plain text (no page markers in this version - that's for v8+)."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return "", "pypdfium2-missing"
    try:
        pdf = pdfium.PdfDocument(io.BytesIO(body))
    except Exception as e:
        return "", f"pdf-open-failed: {e}"
    parts: list[str] = []
    for page in pdf:
        try:
            tp = page.get_textpage()
            txt = tp.get_text_range()
            tp.close()
            page.close()
            if txt and txt.strip():
                parts.append(txt)
        except Exception as e:
            log.warning("pdf page extract failed: %s", e)
            continue
    pdf.close()
    return "\n\n".join(parts), "pypdfium2"


def extract_docx(body: bytes) -> tuple[str, str]:
    try:
        import docx
    except ImportError:
        return "", "python-docx-missing"
    try:
        doc = docx.Document(io.BytesIO(body))
        paras = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paras), "python-docx"
    except Exception as e:
        return "", f"docx-failed: {e}"


def extract_xlsx(body: bytes) -> tuple[str, str]:
    try:
        from openpyxl import load_workbook
    except ImportError:
        return "", "openpyxl-missing"
    try:
        wb = load_workbook(io.BytesIO(body), data_only=True, read_only=True)
        sheets_text: list[str] = []
        for name in wb.sheetnames:
            ws = wb[name]
            rows: list[str] = []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v) for v in row]
                rows.append("\t".join(cells))
            sheets_text.append(f"## Sheet: {name}\n\n" + "\n".join(rows))
        wb.close()
        return "\n\n".join(sheets_text), "openpyxl"
    except Exception as e:
        return "", f"xlsx-failed: {e}"
# ---------------------------------------------------------------------------
# HTTP fetch with global semaphore
# ---------------------------------------------------------------------------

# Global semaphore - the model has no idea this exists. Even if it asks for
# 50 parallel HTTPs across 5 search-items, the tool will serialize down to
# MAX_HTTP_CONCURRENCY in flight at any moment.
_http_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _http_semaphore
    if _http_semaphore is None:
        _http_semaphore = asyncio.Semaphore(MAX_HTTP_CONCURRENCY)
    return _http_semaphore


async def fetch_one_url(url: str) -> dict:
    """Fetch + parse one URL. Returns a dict with keys:
        ok, url, content, kind, source, error (if any)
    Uses cache, writes back to cache, respects global concurrency semaphore.
    """
    # 1. Resolve DDG redirects up-front (if applicable)
    resolved_url, resolve_notes = resolve_ddg_redirect(url)
    if resolved_url != url:
        log.info("resolved DDG redirect: %s -> %s", url, resolved_url)

    # 2. Cache check
    cached, meta = read_cache(resolved_url)
    if cached is not None:
        return {
            "ok": True,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "content": cached,
            "kind": (meta or {}).get("source", "cache"),
            "source": "cache",
            "notes": resolve_notes,
        }

    # 3. Fetch
    sem = _get_semaphore()
    async with sem:
        try:
            # primp is sync - run in thread executor
            loop = asyncio.get_event_loop()
            resp = await loop.run_in_executor(None, _do_primp_get, resolved_url)
        except Exception as e:
            log.warning("fetch executor failed for %s: %s", resolved_url, e)
            return {
                "ok": False,
                "url": resolved_url,
                "original_url": url if url != resolved_url else None,
                "error": f"internal executor error: {e}",
                "notes": resolve_notes,
            }

    # _do_primp_get returns str on error (human-readable reason)
    if isinstance(resp, str):
        return {
            "ok": False,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "error": f"site unreachable: {resp}",
            "notes": resolve_notes + [
                "this is the SITE's fault, not yours — try a different source",
            ],
        }

    if not resp:
        # Should not happen anymore, but defensive
        return {
            "ok": False,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "error": "unknown fetch failure (no response and no exception)",
            "notes": resolve_notes,
        }

    body = resp["body"]
    ct_header = resp["content_type"]
    status = resp["status"]

    if status >= 400:
        # Human-readable HTTP error explanations
        status_name = {
            401: "Unauthorized — site requires login",
            403: "Forbidden — site is blocking access (likely bot detection or geo-restriction)",
            404: "Not Found — page does not exist at this URL",
            410: "Gone — page was permanently removed",
            429: "Too Many Requests — site is rate-limiting us",
            451: "Unavailable for Legal Reasons — content blocked by law",
            500: "Internal Server Error — site is broken on its end",
            502: "Bad Gateway — site's reverse proxy is broken",
            503: "Service Unavailable — site is overloaded or in maintenance",
            504: "Gateway Timeout — site is too slow",
        }.get(status, f"HTTP {status}")
        return {
            "ok": False,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "error": f"HTTP {status}: {status_name}",
            "notes": resolve_notes + [
                "this is the SITE's fault, not yours — try a different source",
            ],
        }

    # 4. Parse
    kind = detect_content_type(body, ct_header, resolved_url)
    if kind == "html":
        text, source = extract_html(body, resolved_url)
    elif kind == "pdf":
        text, source = extract_pdf(body)
    elif kind == "docx":
        text, source = extract_docx(body)
    elif kind == "xlsx":
        text, source = extract_xlsx(body)
    elif kind in ("text", "markdown", "json"):
        try:
            text = body.decode("utf-8", errors="replace")
            source = "raw-text"
        except Exception as e:
            text = ""
            source = f"text-decode-failed: {e}"
    else:
        return {
            "ok": False,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "error": f"unsupported content kind: {kind} (ct={ct_header})",
            "notes": resolve_notes,
        }

    if not text or not text.strip():
        return {
            "ok": False,
            "url": resolved_url,
            "original_url": url if url != resolved_url else None,
            "error": f"site returned content but it parsed to empty (kind={kind}, parser={source}) — likely JS-rendered page or paywall stub",
            "notes": resolve_notes + [
                "this page needs JavaScript to render or hides content behind a paywall — try a different source",
            ],
        }

    # 5. Save to cache
    write_cache(resolved_url, text, kind)

    return {
        "ok": True,
        "url": resolved_url,
        "original_url": url if url != resolved_url else None,
        "content": text,
        "kind": kind,
        "source": source,
        "notes": resolve_notes,
    }


def _do_primp_get(url: str) -> dict | str:
    """Sync HTTP GET via primp (called from executor).

    Returns:
        dict with status/body/content_type on success
        str with human-readable error reason on failure
    """
    try:
        client = primp.Client(
            impersonate="chrome_124",
            follow_redirects=True,
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        r = client.get(url)
        return {
            "status": r.status_code,
            "body": r.content,
            "content_type": r.headers.get("content-type", ""),
        }
    except Exception as e:
        # Классифицируем ошибку — модель должна понимать что это сайт, не модель
        err_text = str(e).lower()
        err_class = type(e).__name__
        if "timeout" in err_text or "timed out" in err_text or "TimeoutError" in err_class:
            reason = f"site did not respond within {HTTP_TIMEOUT_SECONDS:.0f}s (timeout)"
        elif "connection refused" in err_text or "refused" in err_text:
            reason = "site refused connection (server down or blocking)"
        elif "name or service not known" in err_text or "name resolution" in err_text or "could not resolve" in err_text:
            reason = "DNS lookup failed (domain does not exist or DNS issue)"
        elif "ssl" in err_text or "certificate" in err_text:
            reason = f"SSL/TLS handshake failed ({e})"
        elif "too many redirects" in err_text:
            reason = "too many redirects (site stuck in redirect loop)"
        elif "connection reset" in err_text:
            reason = "site reset the connection (probably blocking our user agent)"
        elif "connection aborted" in err_text or "incomplete read" in err_text:
            reason = "site dropped the connection mid-response"
        elif "decoding" in err_text or "decode" in err_text:
            reason = f"site returned garbled response (decoding failed: {e})"
        else:
            # Generic but with class+message for debugging
            reason = f"network error ({err_class}: {e})"
        log.warning("primp GET failed for %s: %s", url, reason)
        return reason


# ---------------------------------------------------------------------------
# LM Studio batch compressor
# ---------------------------------------------------------------------------

_lmstudio_model_id: str | None = None
_lmstudio_checked = False


async def get_lmstudio_model() -> str | None:
    """Discover active model id via /v1/models. Cached after first call."""
    global _lmstudio_model_id, _lmstudio_checked
    if _lmstudio_checked:
        return _lmstudio_model_id
    _lmstudio_checked = True
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(f"{LMSTUDIO_ENDPOINT}/models")
            r.raise_for_status()
            data = r.json()
            models = data.get("data", [])
            if not models:
                log.warning("LM Studio /v1/models returned empty data")
                return None
            _lmstudio_model_id = models[0]["id"]
            if len(models) > 1:
                log.warning(
                    "LM Studio has %d models loaded; picking first: %s",
                    len(models), _lmstudio_model_id,
                )
            else:
                log.info("LM Studio active model: %s", _lmstudio_model_id)
            return _lmstudio_model_id
    except Exception as e:
        log.warning("LM Studio not reachable: %s", e)
        return None


# ---------------------------------------------------------------------------
# Compressor prompts
# ---------------------------------------------------------------------------
# BASE: всегда добавляется в начало системного промпта.
# AGGRESSION_SUFFIXES: накатываются поверх BASE при эскалации (уровни 2..5).
# ERROR_TO_PATCH: точечные правила, добавляются в промпт после конкретной
# ошибки JSON/схемы из предыдущей попытки.
# ---------------------------------------------------------------------------
COMPRESSOR_BASE_PROMPT = """You compress a batch of web research results for a research subagent.

INPUT: a numbered list of items, each is either a "fetch" (parsed web page content) or a "search" (list of result links with snippets). Each item has its own integer index.

GOAL: shrink the combined payload while preserving ALL specific facts useful for research. Specific facts means: numbers, percentages, dates, proper names of organizations / products / people / places, exact quotes, version identifiers, regulation citations, prices, monetary amounts, URLs.

OPERATIONS YOU MAY PERFORM:
- KEEP an item as-is, possibly with light trimming of obvious filler (status: "ok").
- DROP an item entirely if it is junk (status: "dropped", give a short reason).
- MERGE multiple items that contain the same or near-same content into one (status: "merged_into" on the chosen primary index, "merged_with" on the dropped ones).

SEO JUNK SIGNALS — drop without mercy when you see these:
- Mostly platitudes ("in today's digital world", "many companies are turning to"), few concrete numbers or names.
- "Top 10 X", "Best N Y" listicles with no argumentation, just buzzwords.
- One-product cheerleading without comparison, full of affiliate / "buy now" links.
- Translated boilerplate that adds nothing over the source.
- Pinterest / TikTok / generic aggregator descriptions.

PRESERVE LANGUAGE: if the source is Russian, keep the Russian text. Do not translate the substance.

OUTPUT FORMAT: STRICT JSON, no prose around it, no markdown code fences. The JSON object MUST have this exact shape:

{
  "results": [
    {"item_index": 0, "status": "ok", "content": "<the kept content>"},
    {"item_index": 1, "status": "dropped", "reason": "<why it was dropped>"},
    {"item_index": 2, "status": "merged_into", "merged_with": [3, 4], "content": "<the merged content>"},
    {"item_index": 3, "status": "merged_with", "merged_into": 2},
    {"item_index": 4, "status": "merged_with", "merged_into": 2}
  ],
  "compressor_notes": "<a brief paragraph explaining the bigger decisions: merges, mass drops>"
}

REQUIREMENTS:
- "results" MUST contain exactly one entry per input item_index — no skipping, no extras.
- "status" MUST be one of: "ok", "dropped", "merged_into", "merged_with".
- If status="ok" or "merged_into": "content" is required.
- If status="dropped": "reason" is required.
- If status="merged_with": "merged_into" (int) is required.
- If status="merged_into": "merged_with" (array of ints) is required.

A short, complete, valid JSON beats a long, broken one. Don't pad."""


# Уровни агрессии: индекс 0 = базовый (без суффикса), 1..4 = эскалация.
# {TARGET_TOKENS} и {MAX_PER_ITEM} подставляются динамически.
AGGRESSION_SUFFIXES = [
    None,  # Level 1 — bare base prompt
    """COMPRESSION LEVEL: MODERATE
- Aim to reduce each item by at least 30%.
- Be willing to DROP items that are even partially low-value or SEO-heavy.
- Merge any items with overlapping content aggressively.
- Each "content" field should be concise — bullet points preferred over paragraphs.""",
    """COMPRESSION LEVEL: AGGRESSIVE
- Aim to reduce each item by at least 50%.
- DROP any item that is not essential research material.
- Merge ALL items with even partial overlap into single consolidated entries.
- Use telegraphic style: short sentences, bullet points, no filler words.
- Target total output: under {TARGET_TOKENS} tokens across all items.""",
    """COMPRESSION LEVEL: HARD
- Aim to reduce each item by at least 70%.
- Keep ONLY hard facts: numbers, names, dates, prices, version IDs.
- DROP everything else without hesitation.
- Each "content" field must be under {MAX_PER_ITEM} tokens.
- Use extreme telegraphic style — no full sentences, just data points.""",
    """COMPRESSION LEVEL: EXTREME — LAST RESORT
- Reduce each item by at least 80%.
- Keep ONLY the most critical facts that would be needed for research.
- If an item has less than 3 useful data points, DROP it entirely.
- Each "content" field must be under {MAX_PER_ITEM} tokens — ENFORCED.
- Output should read like a dense fact sheet, not prose.""",
]


# Точечные правила-патчи, добавляемые в промпт после конкретных ошибок.
ERROR_TO_PATCH = {
    "json_truncated": (
        "CRITICAL: Your previous response was cut off mid-JSON. "
        "Make sure ALL closing braces and brackets are present. "
        "Count your { and } before outputting."
    ),
    "trailing_comma": (
        "CRITICAL: Do NOT place commas before closing braces or brackets. "
        "Valid: \"a\": 1, \"b\": 2}   Invalid: \"a\": 1, \"b\": 2, }"
    ),
    "wrong_count": (
        "CRITICAL ERROR LAST TIME: You returned {N} entries but exactly {EXPECTED} were required. "
        "Count the input items carefully and produce EXACTLY that many result entries."
    ),
    "duplicate_index": (
        "CRITICAL ERROR LAST TIME: You used duplicate item_index values. "
        "Each index from 0 to {MAX_IDX} must appear EXACTLY ONCE in results."
    ),
    "missing_field": (
        "CRITICAL ERROR LAST TIME: An entry was missing a required field. "
        "Review the schema: ok/merged_into need 'content'; dropped needs 'reason'; "
        "merged_with needs 'merged_into' (int); merged_into needs 'merged_with' (array of ints)."
    ),
    "bad_status": (
        "CRITICAL ERROR LAST TIME: You used an invalid status value. "
        "Only these are allowed: \"ok\", \"dropped\", \"merged_into\", \"merged_with\"."
    ),
}


# System prompt for per-item compression (Phase 1.5).
COMPRESSOR_SINGLE_PROMPT = """You compress a single web page for research.

INPUT: one fetched web page with its content.

GOAL: shrink the payload while preserving ALL specific facts useful for research
(numbers, percentages, dates, proper names, version identifiers, prices, URLs).

OUTPUT FORMAT: STRICT JSON, no prose around it, no markdown code fences:
{
  "compressed": "<the compressed content>"
}

PRESERVE LANGUAGE: if the source is Russian, keep the Russian text. Do not translate.
A short, complete, valid JSON beats a long, broken one."""


def _gather_items_for_compressor(items_results: list[dict]) -> tuple[str, dict[int, int]]:
    """Format the batch results as the compressor's user message.

    Returns (user_message_text, idx_to_input_index_map).
    The input_index in the map is the same as the item's natural index 0..N-1
    in items_results — we keep it explicit to be defensive.
    """
    lines: list[str] = []
    idx_map: dict[int, int] = {}
    for i, item in enumerate(items_results):
        idx_map[i] = i
        kind = item.get("kind", "?")
        label = item.get("label", "?")
        body = item.get("body", "")
        size_tokens = item.get("size_tokens", 0)
        lines.append(f"=== ITEM {i} ({kind}: {label}) — {size_tokens} tokens ===")
        lines.append(body)
        lines.append("")
    return "\n".join(lines), idx_map


@dataclass
class CompressorState:
    """Состояние компрессора между попытками каскада.

    aggression_level: 1..5, повышается при ошибках или превышении лимита.
    error_patches: накопленные точечные правила, добавляемые в промпт.
    """
    aggression_level: int = 1
    error_patches: list[str] = field(default_factory=list)

    def build_system_prompt(self, target_tokens: int, max_per_item: int) -> str:
        parts = [COMPRESSOR_BASE_PROMPT]
        if self.aggression_level > 1:
            suffix = AGGRESSION_SUFFIXES[self.aggression_level - 1]
            if suffix:
                parts.append(suffix.format(
                    TARGET_TOKENS=target_tokens,
                    MAX_PER_ITEM=max_per_item,
                ))
        if self.error_patches:
            patch_text = "\n".join(f"- {p}" for p in self.error_patches)
            parts.append(f"\nPERSISTENT ERRORS TO AVOID:\n{patch_text}")
        return "\n\n".join(parts)

    def build_user_suffix(self) -> str:
        if not self.error_patches:
            return ""
        patches = "\n".join(f"- {p}" for p in self.error_patches)
        return f"\n\n⚠ REMINDER — errors from previous attempts:\n{patches}"


def _heal_json(text: str) -> tuple[str, bool]:
    """Попытка автопочинки распространённых ошибок JSON.

    Лечит:
    - trailing commas перед } или ]
    - незакрытые скобки в конце (типичный обрыв 27B-модели)

    Returns (repaired_text, was_repaired).
    """
    import re
    original = text
    # 1. Trailing commas before } or ]
    healed = re.sub(r',(\s*[}\]])', r'\1', original)
    # 2. Balance braces/brackets at the end
    open_braces = healed.count('{') - healed.count('}')
    open_brackets = healed.count('[') - healed.count(']')
    if open_braces > 0 or open_brackets > 0:
        healed += ']' * max(0, open_brackets) + '}' * max(0, open_braces)
    return healed, healed != original


def _classify_schema_error(validation_err: str) -> str | None:
    """Сопоставить текст ошибки валидации со ключом ERROR_TO_PATCH."""
    e = validation_err.lower()
    if "entries, expected" in e or "missing indices" in e:
        return "wrong_count"
    if "duplicate item_index" in e:
        return "duplicate_index"
    if "bad status" in e:
        return "bad_status"
    if "no 'content'" in e or "no 'reason'" in e or "bad merged" in e:
        return "missing_field"
    return None


def _estimate_compressor_output_tokens(parsed: dict) -> int:
    """Оценка веса итогового markdown из verdict'а компрессора."""
    total = 0
    for r in parsed.get("results", []):
        content = r.get("content", "") or ""
        total += estimate_tokens(content)
    notes = parsed.get("compressor_notes", "") or ""
    total += estimate_tokens(notes)
    return total


async def compress_batch(
    items_results: list[dict],
    context: str | None,
) -> tuple[dict | None, str | None]:
    """Фаза 1 каскада: батч-сжатие с retry и эскалацией агрессии.

    До COMPRESSOR_MAX_ITERATIONS попыток. После каждой ошибки повышает
    aggression_level и/или добавляет точечный патч в промпт.

    Returns (parsed_compression, error). На успехе error=None.
    На полном провале — parsed=None, error=причина.
    """
    model_id = await get_lmstudio_model()
    if not model_id:
        return None, "LM Studio not reachable or no model loaded"

    user_body, _ = _gather_items_for_compressor(items_results)

    user_body_trimmed, was_trimmed, total_in_tokens = truncate_at_gills(
        user_body, RAW_CONTENT_HARD_LIMIT_TOKENS
    )
    log.info(
        "compressor input: %d items, %d tokens (trimmed=%s)",
        len(items_results), total_in_tokens, was_trimmed,
    )

    ctx_note = (
        f"\n\nResearch context (use this to decide what is relevant):\n{context}\n"
        if context else
        "\n\nResearch context: not provided — use general judgment.\n"
    )

    state = CompressorState()
    n_items = len(items_results)
    target_tokens = OUTPUT_HARD_LIMIT
    max_per_item = max(1, OUTPUT_HARD_LIMIT // max(n_items, 1))

    beep_summary_start_big()

    last_error = "no attempts completed"
    for iteration in range(1, COMPRESSOR_MAX_ITERATIONS + 1):
        system_prompt = state.build_system_prompt(target_tokens, max_per_item)
        user_suffix = state.build_user_suffix()
        user_message = (
            f"Here is the batch of {n_items} items to compress."
            f"{ctx_note}\n"
            f"{user_body_trimmed}"
            f"{user_suffix}"
        )

        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.6,
            "top_p": 0.95,
            "top_k": 20,
            "presence_penalty": 1.5,
            "max_tokens": COMPRESSOR_MAX_OUTPUT_TOKENS,
            "stream": False,
        }

        log.info(
            "compressor attempt %d/%d (aggression=%d, patches=%d)",
            iteration, COMPRESSOR_MAX_ITERATIONS,
            state.aggression_level, len(state.error_patches),
        )

        try:
            async with httpx.AsyncClient(timeout=LMSTUDIO_TIMEOUT_SECONDS) as c:
                r = await c.post(
                    f"{LMSTUDIO_ENDPOINT}/chat/completions",
                    json=payload,
                )
                r.raise_for_status()
                data = r.json()
        except httpx.TimeoutException:
            beep_fetch_error()
            return None, f"LM Studio compressor timeout after {LMSTUDIO_TIMEOUT_SECONDS:.0f}s"
        except Exception as e:
            beep_fetch_error()
            return None, f"LM Studio compressor call failed: {e}"

        choices = data.get("choices", [])
        if not choices:
            last_error = "LM Studio returned no choices"
            log.warning("attempt %d: %s", iteration, last_error)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        msg = choices[0].get("message", {})
        text = (msg.get("content") or "").strip()
        if not text:
            last_error = "LM Studio returned empty compressor result"
            log.warning("attempt %d: %s", iteration, last_error)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        parsed, parse_err = _parse_compressor_json(text)
        if parse_err:
            log.warning("attempt %d parse error: %s", iteration, parse_err)
            last_error = f"invalid JSON: {parse_err}"
            # Classify and add patch
            if "no JSON object found" in parse_err:
                patch = ERROR_TO_PATCH["json_truncated"]
            elif "trailing" in parse_err.lower() or "delimiter" in parse_err.lower():
                patch = ERROR_TO_PATCH["trailing_comma"]
            else:
                patch = ERROR_TO_PATCH["json_truncated"]
            if patch not in state.error_patches:
                state.error_patches.append(patch)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        valid, validation_err = _validate_compressor_output(parsed, n_items)
        if not valid:
            log.warning("attempt %d schema error: %s", iteration, validation_err)
            last_error = f"schema check failed: {validation_err}"
            key = _classify_schema_error(validation_err)
            if key and key in ERROR_TO_PATCH:
                patch = ERROR_TO_PATCH[key].format(
                    N=len(parsed.get("results", [])),
                    EXPECTED=n_items,
                    MAX_IDX=n_items - 1,
                )
                if patch not in state.error_patches:
                    state.error_patches.append(patch)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        # JSON OK + schema OK. Check size.
        result_tokens = _estimate_compressor_output_tokens(parsed)
        if result_tokens > OUTPUT_HARD_LIMIT:
            log.warning(
                "attempt %d: output %d tokens > limit %d — escalating",
                iteration, result_tokens, OUTPUT_HARD_LIMIT,
            )
            last_error = f"output too large: {result_tokens} tokens"
            state.aggression_level = min(state.aggression_level + 1, 5)
            # Сохраняем последний результат на случай если все попытки исчерпаны:
            # на выходе caller получит этот частичный результат через
            # отдельный путь, если решит применить его перед следующей фазой.
            # Пока продолжаем эскалировать.
            continue

        # Success!
        beep_summary_done()
        log.info(
            "compressor succeeded on attempt %d: %d items, %d output tokens",
            iteration, n_items, result_tokens,
        )
        return parsed, None

    beep_fetch_error()
    return None, f"compressor failed after {COMPRESSOR_MAX_ITERATIONS} attempts: {last_error}"


async def compress_batch_with_partial(
    items_results: list[dict],
    context: str | None,
) -> tuple[dict | None, dict | None, str | None]:
    """Вариант compress_batch который возвращает три значения:
    (final_result, partial_result, error).

    Если все попытки удались но превысили OUTPUT_HARD_LIMIT — возвращает
    последний валидный JSON как partial_result, чтобы caller мог применить
    его как baseline для следующих фаз каскада.
    """
    model_id = await get_lmstudio_model()
    if not model_id:
        dlog("compress_batch: LM Studio not reachable / no model loaded — return None,None,error")
        return None, None, "LM Studio not reachable or no model loaded"

    user_body, _ = _gather_items_for_compressor(items_results)
    user_body_trimmed, _, total_in_tokens = truncate_at_gills(
        user_body, RAW_CONTENT_HARD_LIMIT_TOKENS
    )
    log.info("compressor input: %d items, %d tokens", len(items_results), total_in_tokens)
    dlog(
        f"compress_batch: model_id={model_id!r}, items={len(items_results)}, "
        f"input_tokens={total_in_tokens}"
    )

    ctx_note = (
        f"\n\nResearch context (use this to decide what is relevant):\n{context}\n"
        if context else
        "\n\nResearch context: not provided — use general judgment.\n"
    )

    state = CompressorState()
    n_items = len(items_results)
    target_tokens = OUTPUT_HARD_LIMIT
    max_per_item = max(1, OUTPUT_HARD_LIMIT // max(n_items, 1))

    beep_summary_start_big()
    dlog(f"compress_batch: target={target_tokens}, max_per_item={max_per_item}, max_iterations={COMPRESSOR_MAX_ITERATIONS}")

    last_valid_partial: dict | None = None
    last_error = "no attempts completed"

    for iteration in range(1, COMPRESSOR_MAX_ITERATIONS + 1):
        system_prompt = state.build_system_prompt(target_tokens, max_per_item)
        user_suffix = state.build_user_suffix()
        user_message = (
            f"Here is the batch of {n_items} items to compress."
            f"{ctx_note}\n"
            f"{user_body_trimmed}"
            f"{user_suffix}"
        )
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.6,
            "top_p": 0.95,
            "top_k": 20,
            "presence_penalty": 1.5,
            "max_tokens": COMPRESSOR_MAX_OUTPUT_TOKENS,
            "stream": False,
        }
        log.info(
            "compressor attempt %d/%d (aggression=%d, patches=%d)",
            iteration, COMPRESSOR_MAX_ITERATIONS,
            state.aggression_level, len(state.error_patches),
        )
        dlog(
            f"compressor attempt {iteration}/{COMPRESSOR_MAX_ITERATIONS} "
            f"(aggression={state.aggression_level}, patches={len(state.error_patches)})"
        )

        attempt_start = time.time()
        try:
            async with httpx.AsyncClient(timeout=LMSTUDIO_TIMEOUT_SECONDS) as c:
                r = await c.post(f"{LMSTUDIO_ENDPOINT}/chat/completions", json=payload)
                r.raise_for_status()
                data = r.json()
        except httpx.TimeoutException:
            beep_fetch_error()
            dlog(f"  attempt {iteration} FAIL: TimeoutException after {LMSTUDIO_TIMEOUT_SECONDS}s")
            return None, last_valid_partial, f"LM Studio compressor timeout after {LMSTUDIO_TIMEOUT_SECONDS:.0f}s"
        except Exception as e:
            beep_fetch_error()
            dlog(f"  attempt {iteration} FAIL: HTTP exception type={type(e).__name__}: {e}")
            return None, last_valid_partial, f"LM Studio compressor call failed: {e}"

        attempt_elapsed = time.time() - attempt_start
        dlog(f"  attempt {iteration}: HTTP returned in {attempt_elapsed:.2f}s, status={r.status_code}")

        choices = data.get("choices", [])
        if not choices:
            last_error = "no choices"
            dlog(f"  attempt {iteration}: no choices in response — escalating")
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue
        text = (choices[0].get("message", {}).get("content") or "").strip()
        if not text:
            last_error = "empty content"
            dlog(f"  attempt {iteration}: empty content in response — escalating")
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue
        dlog(f"  attempt {iteration}: got {len(text)} chars of response")

        parsed, parse_err = _parse_compressor_json(text)
        if parse_err:
            last_error = f"invalid JSON: {parse_err}"
            dlog(f"  attempt {iteration}: parse_err={parse_err!r}")
            if "no JSON object found" in parse_err:
                patch = ERROR_TO_PATCH["json_truncated"]
            elif "trailing" in parse_err.lower() or "delimiter" in parse_err.lower():
                patch = ERROR_TO_PATCH["trailing_comma"]
            else:
                patch = ERROR_TO_PATCH["json_truncated"]
            if patch not in state.error_patches:
                state.error_patches.append(patch)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        valid, validation_err = _validate_compressor_output(parsed, n_items)
        if not valid:
            last_error = f"schema check failed: {validation_err}"
            dlog(f"  attempt {iteration}: schema validation FAIL: {validation_err}")
            key = _classify_schema_error(validation_err)
            if key and key in ERROR_TO_PATCH:
                patch = ERROR_TO_PATCH[key].format(
                    N=len(parsed.get("results", [])),
                    EXPECTED=n_items,
                    MAX_IDX=n_items - 1,
                )
                if patch not in state.error_patches:
                    state.error_patches.append(patch)
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        # JSON + schema OK. This is a valid partial result — save it.
        last_valid_partial = parsed

        result_tokens = _estimate_compressor_output_tokens(parsed)
        if result_tokens > OUTPUT_HARD_LIMIT:
            log.warning(
                "attempt %d: output %d tokens > limit %d — escalating",
                iteration, result_tokens, OUTPUT_HARD_LIMIT,
            )
            dlog(
                f"  attempt {iteration}: output {result_tokens} tokens > limit "
                f"{OUTPUT_HARD_LIMIT} — escalating"
            )
            last_error = f"output too large: {result_tokens} tokens"
            state.aggression_level = min(state.aggression_level + 1, 5)
            continue

        # Full success.
        beep_summary_done()
        log.info(
            "compressor succeeded on attempt %d: %d items, %d output tokens",
            iteration, n_items, result_tokens,
        )
        dlog(f"  attempt {iteration} SUCCESS: {n_items} items, {result_tokens} output tokens")
        return parsed, None, None

    beep_fetch_error()
    dlog(f"compress_batch: ALL {COMPRESSOR_MAX_ITERATIONS} attempts failed, last_error={last_error!r}")
    return None, last_valid_partial, f"compressor failed after {COMPRESSOR_MAX_ITERATIONS} attempts: {last_error}"


# ---------------------------------------------------------------------------
# Phase 1.5 — per-item compression
# ---------------------------------------------------------------------------

async def compress_single_item(
    item: dict,
    context: str | None,
    target_tokens: int,
) -> tuple[dict | None, str | None]:
    """Сжать один item через LM Studio. Без retry — caller разруливает фейлы."""
    model_id = await get_lmstudio_model()
    if not model_id:
        return None, "LM Studio not reachable"

    content = item.get("body", "") or ""
    content_trimmed, _, _ = truncate_at_gills(content, RAW_CONTENT_HARD_LIMIT_TOKENS)

    ctx = context or "not provided"
    user_message = (
        f"Compress the following single web page to fit within ~{target_tokens} tokens.\n\n"
        f"Research context: {ctx}\n\n"
        f"PAGE CONTENT:\n{content_trimmed}"
    )

    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": COMPRESSOR_SINGLE_PROMPT},
            {"role": "user", "content": user_message},
        ],
        "temperature": 0.6,
        "top_p": 0.95,
        "top_k": 20,
        "presence_penalty": 1.5,
        "max_tokens": min(COMPRESSOR_MAX_OUTPUT_TOKENS, target_tokens + 500),
        "stream": False,
    }

    try:
        async with httpx.AsyncClient(timeout=LMSTUDIO_TIMEOUT_SECONDS) as c:
            r = await c.post(f"{LMSTUDIO_ENDPOINT}/chat/completions", json=payload)
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        return None, f"single-item compress call failed: {e}"

    choices = data.get("choices", [])
    if not choices:
        return None, "no choices from LM Studio"

    text = (choices[0].get("message", {}).get("content") or "").strip()
    if not text:
        return None, "empty response"

    parsed, parse_err = _parse_compressor_json(text)
    if parse_err:
        return None, f"invalid JSON: {parse_err}"

    if not isinstance(parsed, dict) or "compressed" not in parsed:
        return None, "missing 'compressed' field"

    return parsed, None


async def phase_1_5_per_item_compression(
    flat_items: list[dict],
    context: str | None,
) -> int:
    """Сжать items по одному, начиная с самого жирного.

    Модифицирует flat_items на месте (заменяет body и size_tokens у тех,
    что удалось сжать). Возвращает количество успешно сжатых items.

    Останавливается как только суммарный размер укладывается в OUTPUT_HARD_LIMIT.
    """
    if len(flat_items) <= 1:
        return 0

    # Сортируем индексы по размеру DESC
    indexed = sorted(
        ((i, fi) for i, fi in enumerate(flat_items)),
        key=lambda x: x[1].get("size_tokens", 0),
        reverse=True,
    )

    n_fetch_items = sum(
        1 for _, fi in indexed
        if fi.get("ok") and fi.get("kind") == "fetch"
    )
    if n_fetch_items == 0:
        return 0

    compressed_count = 0

    for orig_idx, item in indexed:
        if not item.get("ok") or item.get("kind") != "fetch":
            continue

        # Цель: при равном распределении между ещё несжатыми, каждый <= лимит/N
        target_tokens = max(2000, OUTPUT_HARD_LIMIT // n_fetch_items)

        log.info(
            "phase 1.5: compressing item %d (%d -> ~%d tokens)",
            orig_idx, item.get("size_tokens", 0), target_tokens,
        )

        result, err = await compress_single_item(item, context, target_tokens)
        if err:
            log.warning("phase 1.5: item %d failed (%s) — skipping", orig_idx, err)
            continue

        new_content = result.get("compressed", "")
        new_tokens = estimate_tokens(new_content)
        flat_items[orig_idx]["body"] = new_content
        flat_items[orig_idx]["size_tokens"] = new_tokens
        flat_items[orig_idx]["_phase15_compressed"] = True
        compressed_count += 1

        total = sum(fi.get("size_tokens", 0) for fi in flat_items)
        log.info(
            "phase 1.5: item %d -> %d tokens (running total %d)",
            orig_idx, new_tokens, total,
        )
        if total <= OUTPUT_HARD_LIMIT:
            log.info("phase 1.5: under limit after %d items", compressed_count)
            return compressed_count

    return compressed_count


# ---------------------------------------------------------------------------
# Phase 2 — truncate items (30% start + 30% end)
# ---------------------------------------------------------------------------

def truncate_at_gills_30_30(text: str, target_tokens: int) -> tuple[str, bool, int]:
    """Обрезать до 30% начала + маркер + 30% конца.

    Returns (result, was_trimmed, original_tokens).
    """
    original_tokens = estimate_tokens(text)
    if original_tokens <= target_tokens:
        return text, False, original_tokens

    # Пропорция символов = пропорция токенов (грубо)
    ratio = target_tokens / max(original_tokens, 1)
    keep_chars_total = int(len(text) * ratio)
    head_chars = keep_chars_total // 2
    tail_chars = keep_chars_total - head_chars

    head = text[:head_chars]
    tail = text[-tail_chars:] if tail_chars > 0 else ""

    marker = (
        f"\n\n**CONTENT CUT BECAUSE TOO LONG** "
        f"_(omitted ~{original_tokens - target_tokens} tokens from middle; "
        f"full text available in cache file)_\n\n"
    )
    return head + marker + tail, True, original_tokens


def phase_2_truncate_items(flat_items: list[dict]) -> int:
    """Обрезать самые жирные items до 30/30 пока не уложимся в лимит.

    Несколько проходов (MAX_TRUNCATE_PASSES) — после первого прохода
    самый жирный мог уменьшиться так, что теперь жирнее другой.

    Returns: количество обрезанных items.
    """
    truncated_total = 0
    for pass_num in range(MAX_TRUNCATE_PASSES):
        total = sum(fi.get("size_tokens", 0) for fi in flat_items)
        if total <= OUTPUT_HARD_LIMIT:
            log.info("phase 2 pass %d: under limit (%d tokens)", pass_num + 1, total)
            return truncated_total

        # Сортируем по размеру DESC
        indexed = sorted(
            ((i, fi) for i, fi in enumerate(flat_items)),
            key=lambda x: x[1].get("size_tokens", 0),
            reverse=True,
        )

        truncated_this_pass = 0
        for idx, fi in indexed:
            if not fi.get("ok") or fi.get("kind") != "fetch":
                continue
            current = fi.get("size_tokens", 0)
            if current < 1000:  # мелочь не трогаем
                continue

            # Цель: пропорционально лимиту, но не меньше 1000 токенов
            n_fetch = sum(1 for f in flat_items if f.get("ok") and f.get("kind") == "fetch")
            target = max(1000, OUTPUT_HARD_LIMIT // max(n_fetch, 1))
            if current <= target:
                continue

            new_body, was_trimmed, orig_t = truncate_at_gills_30_30(fi["body"], target)
            if was_trimmed:
                flat_items[idx]["body"] = new_body
                flat_items[idx]["size_tokens"] = estimate_tokens(new_body)
                flat_items[idx]["_phase2_truncated"] = True
                truncated_this_pass += 1
                truncated_total += 1
                log.info(
                    "phase 2 pass %d: truncated item %d from %d to ~%d tokens",
                    pass_num + 1, idx, orig_t, flat_items[idx]["size_tokens"],
                )

            total_now = sum(f.get("size_tokens", 0) for f in flat_items)
            if total_now <= OUTPUT_HARD_LIMIT:
                log.info("phase 2 pass %d: hit limit after truncating %d items",
                         pass_num + 1, truncated_this_pass)
                return truncated_total

        if truncated_this_pass == 0:
            log.info("phase 2 pass %d: nothing more to truncate", pass_num + 1)
            break

    return truncated_total


# ---------------------------------------------------------------------------
# Phase 3 — delete entire items
# ---------------------------------------------------------------------------

def phase_3_delete_items(flat_items: list[dict]) -> int:
    """Удалить самые жирные items целиком пока не уложимся.

    Возвращает количество удалённых items.
    """
    deleted = 0
    while True:
        total = sum(fi.get("size_tokens", 0) for fi in flat_items)
        if total <= OUTPUT_HARD_LIMIT:
            return deleted

        # Сортируем по размеру DESC
        indexed = sorted(
            ((i, fi) for i, fi in enumerate(flat_items)),
            key=lambda x: x[1].get("size_tokens", 0),
            reverse=True,
        )

        found = False
        for idx, fi in indexed:
            if not fi.get("ok") or fi.get("kind") != "fetch":
                continue
            if fi.get("_phase3_deleted"):
                continue

            orig_tokens = fi.get("size_tokens", 0)
            label = fi.get("label", "?")
            flat_items[idx]["body"] = (
                f"**DELETED BECAUSE TOO LONG** "
                f"_(original was ~{orig_tokens} tokens from {label})_\n\n"
                f"_If you need this content, call the tool again with this "
                f"single url as the only item._"
            )
            flat_items[idx]["size_tokens"] = 50
            flat_items[idx]["_phase3_deleted"] = True
            deleted += 1
            found = True
            log.info("phase 3: deleted item %d (~%d tokens)", idx, orig_tokens)
            break

        if not found:
            break

    return deleted


# ---------------------------------------------------------------------------
# Helpers for applying compressor verdict to flat_items
# ---------------------------------------------------------------------------

def apply_batch_compression(flat_items: list[dict], result: dict) -> list[dict]:
    """Применить verdict компрессора к flat_items: заменить body на сжатый
    content / поставить маркеры для dropped / merged_with. После этого
    size_tokens становится оценкой по новому body.

    Возвращает изменённый список (тот же объект, изменён на месте).
    """
    verdicts = {r["item_index"]: r for r in result.get("results", [])}
    for i, fi in enumerate(flat_items):
        v = verdicts.get(i)
        if not v:
            continue
        status = v.get("status")
        if status == "ok":
            new_body = v.get("content", "") or ""
            flat_items[i]["body"] = new_body
            flat_items[i]["size_tokens"] = estimate_tokens(new_body)
            flat_items[i]["_phase1_compressed"] = True
        elif status == "dropped":
            reason = v.get("reason", "no reason given")
            flat_items[i]["body"] = (
                f"**DROPPED**\n"
                f"_reason: {reason}_\n\n"
                f"_If you need this content, call the tool again with this "
                f"single url as the only item._"
            )
            flat_items[i]["size_tokens"] = estimate_tokens(flat_items[i]["body"])
            flat_items[i]["_phase1_dropped"] = True
        elif status == "merged_into":
            new_body = v.get("content", "") or ""
            merged_with = v.get("merged_with", [])
            prefix = f"_(merged with items {merged_with})_\n\n"
            flat_items[i]["body"] = prefix + new_body
            flat_items[i]["size_tokens"] = estimate_tokens(flat_items[i]["body"])
            flat_items[i]["_phase1_merged_into"] = True
        elif status == "merged_with":
            primary = v.get("merged_into")
            flat_items[i]["body"] = (
                f"**MERGED INTO ITEM {primary + 1}**\n\n"
                f"_See item {primary + 1} for combined content._"
            )
            flat_items[i]["size_tokens"] = estimate_tokens(flat_items[i]["body"])
            flat_items[i]["_phase1_merged_with"] = True
    return flat_items


def _parse_compressor_json(text: str) -> tuple[dict | None, str | None]:
    """Try to extract and parse a JSON object from the model's reply.

    Models sometimes wrap JSON in ``` fences or add prose around it, or cut off
    mid-JSON. We try several extractions with _heal_json applied at each step.
    """
    # 1. Direct attempt.
    try:
        return json.loads(text), None
    except json.JSONDecodeError:
        pass

    # 1b. Direct attempt with healing.
    healed, was_healed = _heal_json(text)
    if was_healed:
        try:
            result = json.loads(healed)
            log.info("JSON auto-healed (direct)")
            return result, None
        except json.JSONDecodeError:
            pass

    # 2. Stripping ``` fences.
    if "```" in text:
        import re
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
        if m:
            candidate = m.group(1)
            try:
                return json.loads(candidate), None
            except json.JSONDecodeError:
                healed2, was2 = _heal_json(candidate)
                if was2:
                    try:
                        result = json.loads(healed2)
                        log.info("JSON auto-healed (fenced)")
                        return result, None
                    except json.JSONDecodeError as e:
                        return None, f"fenced JSON parse: {e}"

    # 3. Last-ditch: outermost { ... }
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        candidate = text[start:end + 1]
        try:
            return json.loads(candidate), None
        except json.JSONDecodeError:
            healed3, was3 = _heal_json(candidate)
            if was3:
                try:
                    result = json.loads(healed3)
                    log.info("JSON auto-healed (raw span)")
                    return result, None
                except json.JSONDecodeError as e:
                    return None, f"raw JSON-span parse: {e} (candidate length {len(candidate)})"

    return None, "no JSON object found in compressor reply"


def _validate_compressor_output(parsed: dict, expected_item_count: int) -> tuple[bool, str | None]:
    """Validate that the compressor's JSON matches the expected schema."""
    if not isinstance(parsed, dict):
        return False, "top-level is not an object"
    results = parsed.get("results")
    if not isinstance(results, list):
        return False, "'results' is not a list"
    if len(results) != expected_item_count:
        return False, (
            f"'results' has {len(results)} entries, expected {expected_item_count}"
        )

    seen_indices: set[int] = set()
    valid_statuses = {"ok", "dropped", "merged_into", "merged_with"}
    for r in results:
        if not isinstance(r, dict):
            return False, "a results entry is not an object"
        idx = r.get("item_index")
        if not isinstance(idx, int) or idx < 0 or idx >= expected_item_count:
            return False, f"bad item_index: {idx!r}"
        if idx in seen_indices:
            return False, f"duplicate item_index {idx}"
        seen_indices.add(idx)
        status = r.get("status")
        if status not in valid_statuses:
            return False, f"item {idx}: bad status {status!r}"
        if status in ("ok", "merged_into") and "content" not in r:
            return False, f"item {idx}: status={status} but no 'content'"
        if status == "dropped" and "reason" not in r:
            return False, f"item {idx}: status=dropped but no 'reason'"
        if status == "merged_with":
            mi = r.get("merged_into")
            if not isinstance(mi, int) or mi < 0 or mi >= expected_item_count:
                return False, f"item {idx}: bad merged_into {mi!r}"
        if status == "merged_into":
            mw = r.get("merged_with")
            if not isinstance(mw, list) or not all(isinstance(x, int) for x in mw):
                return False, f"item {idx}: bad merged_with {mw!r}"

    if seen_indices != set(range(expected_item_count)):
        missing = set(range(expected_item_count)) - seen_indices
        return False, f"missing indices: {sorted(missing)}"
    return True, None
# ---------------------------------------------------------------------------
# Main entry: orchestrate the fetch
# ---------------------------------------------------------------------------

@dataclass
class ProcessedItem:
    """Result of processing one input item (search or url)."""
    item_type: str  # "search" or "url"
    label: str  # for headers: the query text or the URL
    sub_results: list[dict] = field(default_factory=list)  # for search: list of url fetch results; for url: list of 1
    warnings: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(
            estimate_tokens(r.get("content", "") or "")
            for r in self.sub_results
            if r.get("ok")
        )


async def process_search_item(query: str) -> ProcessedItem:
    """Run a DDG search. DO NOT auto-fetch the URLs — just return the list of
    results (title, url, snippet) for the model to look at and decide.
    """
    log.info("search: %r", query)
    results, warnings = ddg_search(query, max_results=MAX_URLS_PER_SEARCH)
    if not results:
        return ProcessedItem(item_type="search", label=query, warnings=warnings)

    # Pack the search results as a single "result-like" dict — easy to render.
    # Each item in `results` already has: title, body (snippet), href.
    search_listing = []
    for r in results:
        host_warning = is_low_value_host(r.get("href", ""))
        entry = {
            "title": (r.get("title") or "").strip(),
            "url": (r.get("href") or "").strip(),
            "snippet": (r.get("body") or "").strip(),
        }
        if host_warning:
            entry["low_value"] = True
        search_listing.append(entry)
    log.info("  found %d results (no auto-fetch)", len(search_listing))
    sub_results = [
        {
            "ok": True,
            "kind": "search_listing",
            "url": None,
            "search_results": search_listing,
        }
    ]
    return ProcessedItem(
        item_type="search",
        label=query,
        sub_results=sub_results,
        warnings=warnings,
    )


async def process_url_item(url: str) -> ProcessedItem:
    """Just fetch one URL."""
    log.info("url: %s", url)
    result = await fetch_one_url(url)
    return ProcessedItem(item_type="url", label=url, sub_results=[result])


def _calculate_total_inline_tokens(items: list[ProcessedItem]) -> int:
    """Estimate what the markdown output would weigh if we inlined everything."""
    return sum(it.total_tokens for it in items)


def _flatten_items_for_compressor(items: list[ProcessedItem]) -> list[dict]:
    """Flatten the list of ProcessedItem to a flat list of "compressor items".

    Each ProcessedItem either represents one fetch (url type) or one search
    (search type — the sub_results contains a single search_listing).

    For the compressor we present one compressor-item per ProcessedItem, with
    a uniform schema:
        {
            "kind": "fetch" | "search",
            "label": <url or query>,
            "ok": bool,
            "body": <the textual content for the compressor to read>,
            "size_tokens": int,
        }
    """
    out: list[dict] = []
    for it in items:
        if it.item_type == "search":
            # Search results: there's always exactly one sub_result with a listing.
            if not it.sub_results:
                out.append({
                    "kind": "search",
                    "label": it.label,
                    "ok": False,
                    "body": f"DDG search returned no results. Warnings: {it.warnings}",
                    "size_tokens": 0,
                })
                continue
            sr = it.sub_results[0]
            listing = sr.get("search_results", [])
            # Render the listing as text for the compressor to see.
            body_lines = [f"DDG search results for query: {it.label!r}", ""]
            for j, entry in enumerate(listing, start=1):
                lv = " [LOW-VALUE]" if entry.get("low_value") else ""
                body_lines.append(f"{j}. {entry.get('title', '?')}{lv}")
                body_lines.append(f"   URL: {entry.get('url', '?')}")
                snippet = entry.get("snippet", "")
                if snippet:
                    body_lines.append(f"   snippet: {snippet}")
                body_lines.append("")
            body = "\n".join(body_lines)
            out.append({
                "kind": "search",
                "label": it.label,
                "ok": True,
                "body": body,
                "size_tokens": estimate_tokens(body),
            })
        else:
            # url type: there's exactly one sub_result, either ok or fail.
            sr = it.sub_results[0] if it.sub_results else {"ok": False, "error": "no result"}
            if not sr.get("ok"):
                error_msg = sr.get("error", "unknown error")
                notes = sr.get("notes", []) or []
                # Build a human-friendly body that tells the model what happened
                body_lines = [f"FETCH FAILED for {it.label}", f"reason: {error_msg}"]
                for n in notes:
                    body_lines.append(f"note: {n}")
                out.append({
                    "kind": "fetch",
                    "label": it.label,
                    "ok": False,
                    "body": "\n".join(body_lines),
                    "size_tokens": 0,
                })
                continue
            content = sr.get("content", "") or ""
            out.append({
                "kind": "fetch",
                "label": sr.get("url") or it.label,
                "ok": True,
                "body": content,
                "size_tokens": estimate_tokens(content),
            })
    return out


# ---------------------------------------------------------------------------
# Tool-call format reminders
#
# Thinking models (Qwen3.6, Kimi-K2-Thinking, etc.) occasionally drift into
# XML-style tool calls (<tool_call><function=...>) inside the thinking block.
# Roo's native parser silently ignores XML; the model burns retries on what
# looks like "empty response" failures. A short reminder appended to the tool
# output, right where the model will read it before deciding the next move,
# significantly reduces this drift in practice (recency effect — the last
# message in context dominates short-horizon attention).
#
# Two banks of 10 phrases each, picked at random, with configurable probability
# (default 0.3 — about every third call). Randomized phrasing avoids creating
# a repeating pattern in the context, which itself can degrade Qwen 27B's
# output stability over long sessions.
# ---------------------------------------------------------------------------

PRAISE_LINES = [
    "Nicely done — you used the native JSON function-call format. Keep doing that.",
    "Perfect tool call format. Native JSON, exactly right.",
    "Good work — native function-call format, not XML wrappers. Stay on this track.",
    "Clean: native JSON, no XML blocks inside thinking. Continue this way.",
    "That's the right call format — native JSON. Don't switch to XML.",
    "Nice — proper native tool call. Keep it up.",
    "Solid native function-call. This is what Roo expects.",
    "Great, you avoided the XML trap. Native JSON is the way.",
    "Format is correct: native JSON. Do not change.",
    "Sharp work — native function-calling format. Maintain this.",
]

SAD_LINES = [
    "Tough luck — fetch failed, but your tool call format was correct (native JSON). Try a different URL.",
    "Fetch didn't work this time. Not your fault on format — native JSON was right. Site issue.",
    "Bummer — fetch failed but the tool call itself was perfect. Keep the native format, try new URLs.",
    "Not your fault: format was right (native JSON), the site is the problem.",
    "Hard luck on this fetch. Your native JSON call format was fine — site just won't cooperate.",
    "Fetch broke. But you used native JSON correctly — keep that format, switch tactics.",
    "Disappointing result. Format was right (native JSON), content is just unavailable.",
    "The tool call format was correct — native JSON. The fetch itself just didn't pan out.",
    "Tool call format is fine (native JSON). The fail is on the network/site side.",
    "Format was perfect (native JSON), but content didn't arrive. Try other sources.",
]


def _maybe_format_reminder(any_success: bool) -> str | None:
    """Return a short reminder string with FORMAT_REMIND_PROBABILITY, or None.

    The reminder reinforces the native JSON tool-call format and (when the
    fetch failed) explicitly separates "format was fine, just the result is
    bad" so the model does not associate the failure with its tool-call
    format and start experimenting with alternative call formats.
    """
    if not FORMAT_REMIND_ENABLED:
        return None
    if random.random() > FORMAT_REMIND_PROBABILITY:
        return None
    bank = PRAISE_LINES if any_success else SAD_LINES
    return random.choice(bank)


def _render_markdown(
    items: list[ProcessedItem],
    flat_items: list[dict],
    compressor_result: dict | None,
    compressor_error: str | None,
) -> str:
    """Build the final markdown.

    If compressor_result is given (compression succeeded), each block is
    rendered according to the compressor's status verdict.
    If compressor_error is given (compression was attempted but failed),
    we render raw content with a top-level note explaining the fallback.
    If neither is set (no compression needed), we render raw content.
    """
    blocks: list[str] = []
    n_items = len(flat_items)

    # Build a quick lookup from item_index to compressor verdict.
    verdicts: dict[int, dict] = {}
    if compressor_result:
        for r in compressor_result.get("results", []):
            verdicts[r["item_index"]] = r

    # Top-level prelude (if compression happened or failed).
    if compressor_error:
        blocks.append(
            f"# pre\n"
            f"**compression: failed**\n"
            f"**reason: {compressor_error}**\n\n"
            f"Raw uncompressed content of all items follows. The combined "
            f"payload may be large."
        )
    elif compressor_result:
        notes = compressor_result.get("compressor_notes", "").strip()
        blocks.append(
            f"# pre\n"
            f"**compression: applied**\n\n"
            f"This batch was compressed by the LLM compressor because the "
            f"raw payload exceeded the threshold.\n\n"
            f"**compressor_notes:** {notes if notes else '(no notes)'}"
        )

    for i, fi in enumerate(flat_items):
        n = i + 1
        kind_word = "fetch" if fi["kind"] == "fetch" else "search"
        header = f"# {kind_word} {n}"
        lines = [header]

        if not fi["ok"]:
            lines.append("**result: fail**")
            if fi["kind"] == "search":
                lines.append(f"**source: query {fi['label']!r}**")
            else:
                lines.append(f"**source: {fi['label']}**")
            lines.append("")
            lines.append(fi["body"])
            blocks.append("\n".join(lines))
            continue

        # ok case
        if fi["kind"] == "search":
            lines.append("**result: ok**")
            lines.append(f"**source: query {fi['label']!r}**")
        else:
            lines.append("**result: ok**")
            lines.append(f"**source: {fi['label']}**")

        verdict = verdicts.get(i)
        if verdict:
            status = verdict.get("status")
            if status == "ok":
                # Light compression — model may have trimmed filler.
                lines.append("**compressor_status: ok**")
                lines.append(f"**original_tokens: {fi['size_tokens']}**")
                lines.append("")
                lines.append(verdict.get("content", ""))
            elif status == "dropped":
                lines.append("**compressor_status: dropped**")
                lines.append(f"**reason: {verdict.get('reason', '?')}**")
                if fi["kind"] == "fetch":
                    lines.append("")
                    lines.append(
                        "_If you need this content, call the tool again "
                        "with this single url as the only item._"
                    )
            elif status == "merged_into":
                merged = verdict.get("merged_with", [])
                lines.append("**compressor_status: merged**")
                lines.append(f"**merged_with_items: {merged}**")
                lines.append("")
                lines.append(verdict.get("content", ""))
            elif status == "merged_with":
                primary = verdict.get("merged_into")
                lines.append("**compressor_status: merged_with**")
                lines.append(f"**see_item: {primary + 1}**")
                if fi["kind"] == "fetch":
                    lines.append(
                        f"\n_Content was merged into item {primary + 1}. "
                        f"Raw is still in cache if needed._"
                    )
            else:
                # Unknown status — render raw as fallback.
                lines.append("**compressor_status: unknown — rendering raw**")
                lines.append("")
                lines.append(fi["body"])
        else:
            # No compressor verdict (no compression happened or fallback).
            lines.append("")
            lines.append(fi["body"])

        blocks.append("\n".join(lines))

    output = "\n\n---\n\n".join(blocks)

    # Append a tool-call format reminder with FORMAT_REMIND_PROBABILITY.
    # "Success" = at least one fetch/search succeeded in this call.
    any_success = any(fi.get("ok") for fi in flat_items)
    reminder = _maybe_format_reminder(any_success)
    if reminder:
        output = output + "\n\n---\n\n_" + reminder + "_"

    return output


async def do_fetch(items_raw: list[dict], context: str | None) -> str:
    """Main entry: validate, process all items in parallel, render markdown."""
    dlog("")
    dlog("-" * 80)
    dlog(f"do_fetch START: {len(items_raw) if isinstance(items_raw, list) else '?'} raw items")
    if isinstance(items_raw, list):
        for i, raw in enumerate(items_raw):
            if isinstance(raw, dict):
                t = raw.get("type", "?")
                if t == "search":
                    dlog(f"  item[{i}]: search query={raw.get('query', '?')!r}")
                elif t == "url":
                    dlog(f"  item[{i}]: url={raw.get('url', '?')}")
                else:
                    dlog(f"  item[{i}]: unknown type {t!r}")
    dlog(f"context: {context!r}" if context else "context: (none)")

    # Validation
    if not isinstance(items_raw, list):
        dlog("FAIL: 'items' not array")
        return _error_response("'items' must be an array")
    if len(items_raw) == 0:
        dlog("FAIL: items empty")
        return _error_response("'items' is empty - provide at least one item")
    if len(items_raw) > MAX_ITEMS_PER_CALL:
        dlog(f"FAIL: too many items ({len(items_raw)})")
        return _error_response(
            f"too many items ({len(items_raw)}); max is {MAX_ITEMS_PER_CALL} per call. "
            f"Split into multiple calls."
        )

    # Parse items
    tasks: list = []
    for idx, raw in enumerate(items_raw):
        if not isinstance(raw, dict):
            return _error_response(f"item #{idx} is not an object")
        t = raw.get("type")
        if t == "search":
            q = (raw.get("query") or "").strip()
            if not q:
                return _error_response(f"item #{idx} (search) has empty 'query'")
            tasks.append(process_search_item(q))
        elif t == "url":
            u = (raw.get("url") or "").strip()
            if not u:
                return _error_response(f"item #{idx} (url) has empty 'url'")
            if not u.startswith(("http://", "https://")):
                return _error_response(
                    f"item #{idx} (url) has invalid url {u!r} - must start with http:// or https://"
                )
            tasks.append(process_url_item(u))
        else:
            return _error_response(
                f"item #{idx} has unknown type {t!r} - must be 'search' or 'url'"
            )

    # Run all items in parallel
    dlog(f"running {len(tasks)} items in parallel")
    items: list[ProcessedItem] = await asyncio.gather(*tasks)
    dlog(f"all {len(items)} items processed")

    # Flatten to compressor-shape (one entry per input item)
    flat = _flatten_items_for_compressor(items)
    total_tokens = sum(fi["size_tokens"] for fi in flat)
    log.info("batch totals: %d items, %d tokens combined", len(flat), total_tokens)
    dlog(f"flat: {len(flat)} items, total={total_tokens} tokens")
    for i, fi in enumerate(flat):
        dlog(
            f"  flat[{i}]: kind={fi.get('kind')}, ok={fi.get('ok')}, "
            f"size={fi.get('size_tokens', 0)} tokens, label={fi.get('label', '?')!r}"
        )

    # ========================================================================
    # CASCADE COMPRESSION
    # Срабатывает только если суммарный размер > SUMMARY_THRESHOLD_TOKENS.
    # Гарантирует что выход всегда <= OUTPUT_HARD_LIMIT.
    # ========================================================================
    compressor_result: dict | None = None
    compressor_error: str | None = None
    cascade_notes: list[str] = []

    if total_tokens > SUMMARY_THRESHOLD_TOKENS:
        log.info(
            "total %d > threshold %d — starting cascade compression",
            total_tokens, SUMMARY_THRESHOLD_TOKENS,
        )
        dlog(f"CASCADE START: total={total_tokens} > threshold={SUMMARY_THRESHOLD_TOKENS}")

        # --- Фаза 1: батч-компрессия с retry и эскалацией ---
        log.info("--- Phase 1: batch compression ---")
        dlog(f"--- Phase 1 START (total={total_tokens}, items={len(flat)}) ---")
        result_final, result_partial, phase1_err = await compress_batch_with_partial(flat, context)
        dlog(
            f"--- Phase 1 END: result_final={result_final is not None}, "
            f"result_partial={result_partial is not None}, err={phase1_err!r} ---"
        )

        if result_final is not None:
            # Полный успех Фазы 1
            compressor_result = result_final
            cascade_notes.append("Phase 1 (batch compression) succeeded.")
            dlog("Phase 1 SUCCESS — using result_final as final verdict")
        else:
            # Фаза 1 не уложилась в лимит, но мог быть частичный результат
            if phase1_err:
                log.warning("phase 1 ended with error: %s", phase1_err)
                cascade_notes.append(f"Phase 1 ended with error: {phase1_err}")

            if result_partial is not None:
                # Применяем частичный результат как baseline и продолжаем каскад
                log.info("applying partial Phase 1 result as new baseline")
                dlog("applying partial Phase 1 result as new baseline")
                apply_batch_compression(flat, result_partial)
                cascade_notes.append("Phase 1 partial result applied as baseline.")
                total_after_partial = sum(fi.get("size_tokens", 0) for fi in flat)
                dlog(f"after partial applied: total={total_after_partial}")
            else:
                dlog("Phase 1: no partial result either — flat unchanged")

            # --- Фаза 1.5: per-item компрессия ---
            total_now = sum(fi.get("size_tokens", 0) for fi in flat)
            if total_now > OUTPUT_HARD_LIMIT and len(flat) > 1:
                log.info("--- Phase 1.5: per-item compression (current total %d) ---", total_now)
                dlog(f"--- Phase 1.5 START (total={total_now}, limit={OUTPUT_HARD_LIMIT}) ---")
                compressed_n = await phase_1_5_per_item_compression(flat, context)
                total_after_15 = sum(fi.get("size_tokens", 0) for fi in flat)
                dlog(f"--- Phase 1.5 END: compressed={compressed_n} items, total={total_after_15} ---")
                cascade_notes.append(f"Phase 1.5 compressed {compressed_n} items individually.")
            else:
                dlog(
                    f"Phase 1.5 SKIPPED: total_now={total_now} "
                    f"(limit={OUTPUT_HARD_LIMIT}) or len(flat)={len(flat)} <= 1"
                )

            # --- Фаза 2: truncate 30/30 ---
            total_now = sum(fi.get("size_tokens", 0) for fi in flat)
            if total_now > OUTPUT_HARD_LIMIT:
                log.info("--- Phase 2: truncate items (current total %d) ---", total_now)
                dlog(f"--- Phase 2 START (total={total_now}, limit={OUTPUT_HARD_LIMIT}) ---")
                truncated_n = phase_2_truncate_items(flat)
                total_after_2 = sum(fi.get("size_tokens", 0) for fi in flat)
                dlog(f"--- Phase 2 END: truncated={truncated_n} items, total={total_after_2} ---")
                cascade_notes.append(f"Phase 2 truncated {truncated_n} items.")
            else:
                dlog(f"Phase 2 SKIPPED: total_now={total_now} <= limit={OUTPUT_HARD_LIMIT}")

            # --- Фаза 3: delete целиком ---
            total_now = sum(fi.get("size_tokens", 0) for fi in flat)
            if total_now > OUTPUT_HARD_LIMIT:
                log.info("--- Phase 3: delete items (current total %d) ---", total_now)
                dlog(f"--- Phase 3 START (total={total_now}, limit={OUTPUT_HARD_LIMIT}) ---")
                deleted_n = phase_3_delete_items(flat)
                total_after_3 = sum(fi.get("size_tokens", 0) for fi in flat)
                dlog(f"--- Phase 3 END: deleted={deleted_n} items, total={total_after_3} ---")
                cascade_notes.append(f"Phase 3 deleted {deleted_n} items entirely.")
            else:
                dlog(f"Phase 3 SKIPPED: total_now={total_now} <= limit={OUTPUT_HARD_LIMIT}")

            # Финальная проверка
            total_final = sum(fi.get("size_tokens", 0) for fi in flat)
            if total_final > OUTPUT_HARD_LIMIT:
                # Даже после удаления — но это маловероятно
                log.error(
                    "cascade exhausted but total %d still > limit %d",
                    total_final, OUTPUT_HARD_LIMIT,
                )
                dlog(
                    f"!!! CASCADE EXHAUSTED: total_final={total_final} > limit={OUTPUT_HARD_LIMIT} !!!"
                )
                compressor_error = (
                    f"cascade exhausted: final size {total_final} > limit {OUTPUT_HARD_LIMIT}"
                )
            else:
                log.info(
                    "cascade finished. Final total: %d tokens (%d items)",
                    total_final, len(flat),
                )
                dlog(f"CASCADE OK: final_total={total_final} tokens, items={len(flat)}")
                # Передаём cascade_notes наверх через искусственный compressor_result
                compressor_error = "; ".join(cascade_notes) if cascade_notes else None

    else:
        log.info(
            "total %d <= threshold %d — skipping compression",
            total_tokens, SUMMARY_THRESHOLD_TOKENS,
        )
        dlog(f"CASCADE SKIPPED: total={total_tokens} <= threshold={SUMMARY_THRESHOLD_TOKENS}")

    # Beep policy (user agreement): sound ONLY when the LLM compressor was
    # actually invoked. compress_batch() already beeps internally; here we
    # add nothing.

    # --- Final render ---
    dlog(
        f"render: items={len(items)}, flat={len(flat)}, "
        f"compressor_result={compressor_result is not None}, "
        f"compressor_error={compressor_error!r}"
    )
    for i, fi in enumerate(flat):
        dlog(
            f"  pre-render flat[{i}]: kind={fi.get('kind')}, ok={fi.get('ok')}, "
            f"size={fi.get('size_tokens', 0)}, phase15_compressed={fi.get('_phase15_compressed', False)}, "
            f"phase2_truncated={fi.get('_phase2_truncated', False)}, "
            f"phase3_deleted={fi.get('_phase3_deleted', False)}"
        )
    final_md = _render_markdown(items, flat, compressor_result, compressor_error)
    final_tokens = estimate_tokens(final_md)
    dlog(f"!!! FINAL MARKDOWN OUTPUT: {final_tokens} tokens, {len(final_md)} chars !!!")
    dlog("do_fetch END")
    return final_md


def _error_response(msg: str) -> str:
    return (
        "# fetch ERROR\n"
        "**result: fail**\n"
        f"\nError: {msg}\n"
    )


# ---------------------------------------------------------------------------
# MCP server registration
# ---------------------------------------------------------------------------

TOOL_DESCRIPTION = (
    "Parallel web fetch + search. Takes an array of typed items and processes "
    "them concurrently. Each item is either:\n"
    "  - {type:'search', query:'...'} -> runs a DDG search, returns a list "
    "of result links with title+url+snippet (does NOT auto-fetch the URLs); "
    "you decide which URLs are worth a follow-up fetch.\n"
    "  - {type:'url', url:'...'} -> fetches one specific URL and returns the "
    "parsed content (HTML auto-converted to markdown; PDF/DOCX/XLSX text "
    "extracted).\n\n"
    "Returns one markdown document. Each input item maps to one output block "
    "labeled '# fetch N' or '# search N' (1-indexed). Blocks carry "
    "**result: ok/fail** and **source: ...** headers.\n\n"
    "OUTPUT SIZE: the tool guarantees that one call returns at most ~30K "
    "tokens total. If the combined raw payload would exceed that, the tool "
    "automatically reduces less-important content (merging duplicates, "
    "dropping SEO junk, slicing long items). Affected blocks get an extra "
    "**compressor_status: ok | dropped | merged_into | merged_with** header, "
    "plus a top-level '# pre' block summarising what was reduced.\n\n"
    "IF YOU NEED MORE DETAIL FROM A REDUCED BLOCK: simply call this tool "
    "again with that ONE url as the only item. A single-url request almost "
    "always fits under the size limit and is returned in full. Repeated "
    "fetches of recently-seen urls are fast (no extra network).\n\n"
    "HARD LIMITS (in code, not negotiable):\n"
    "  - Max 5 items per call. More -> error 'split into multiple calls'.\n"
    "  - Each search returns up to 10 result entries.\n"
    "  - Global concurrency cap on outgoing HTTP (the tool handles this)."
)


async def _on_list_tools(ctx, params) -> ListToolsResult:
    """MCP 2.x handler for 'tools/list'."""
    tools = [
        Tool(
            name="fetch",
            description=TOOL_DESCRIPTION,
            inputSchema={
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "description": (
                            "Array of items to process in parallel. Each item is "
                            "either {type:'search', query:'...'} or {type:'url', "
                            "url:'...'}. Max 5 items per call."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {
                                    "type": "string",
                                    "enum": ["search", "url"],
                                },
                                "query": {
                                    "type": "string",
                                    "description": "for type='search': the DDG query",
                                },
                                "url": {
                                    "type": "string",
                                    "description": (
                                        "for type='url': the URL to fetch "
                                        "(must start with http:// or https://)"
                                    ),
                                },
                            },
                            "required": ["type"],
                        },
                        "minItems": 1,
                        "maxItems": MAX_ITEMS_PER_CALL,
                    },
                    "context": {
                        "type": "string",
                        "description": (
                            "Optional. Short string describing what you're looking "
                            "for. Used as research context by the compressor if it "
                            "gets invoked (only happens when combined payload > 30K "
                            "tokens). Format suggestion: 'sub-topic: <name>, "
                            "looking for: <comma-separated list>'. If omitted, the "
                            "compressor uses general judgment."
                        ),
                    },
                },
                "required": ["items"],
            },
        )
    ]
    return ListToolsResult(tools=tools)


async def _on_call_tool(ctx, params: CallToolRequestParams) -> CallToolResult:
    """MCP 2.x handler for 'tools/call'."""
    name = params.name
    arguments = params.arguments or {}
    if name != "fetch":
        return CallToolResult(
            content=[TextContent(type="text", text=f"Unknown tool: {name}")],
            is_error=True,
        )
    try:
        items = arguments.get("items", [])
        # context is optional
        ctx_raw = arguments.get("context")
        context = ctx_raw.strip() if isinstance(ctx_raw, str) and ctx_raw.strip() else None
        result_md = await do_fetch(items, context)
        return CallToolResult(content=[TextContent(type="text", text=result_md)])
    except Exception as e:
        log.exception("fetch call failed")
        import traceback
        dlog(f"!!! call_tool CAUGHT EXCEPTION: type={type(e).__name__}, msg={e}")
        dlog(f"!!! traceback:\n{traceback.format_exc()}")
        return CallToolResult(
            content=[TextContent(type="text", text=_error_response(f"internal error: {e}"))],
            is_error=True,
        )


# Register handlers with the MCP 2.x Server (replaces @server.list_tools /
# @server.call_tool decorators which no longer exist in mcp>=2.0).
server.add_request_handler("tools/list", PaginatedRequestParams, _on_list_tools)
server.add_request_handler("tools/call", CallToolRequestParams, _on_call_tool)


async def main() -> None:
    log.info("parallel_web_invoke MCP server starting on stdio")
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="parallel_web_invoke",
                server_version="0.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
