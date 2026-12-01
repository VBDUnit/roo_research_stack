#!/usr/bin/env python3
"""
websearch v0.2 - minimal MCP server for Roo Code / LM Studio.

Provides ONE tool: web_search via DuckDuckGo.

v0.2 changes:
  - Empty / DDG-redirect-bait results return ok:false, not fake-success
  - Warning if `site:` operator detected (DDG often silently drops it)
  - URL deduplication
  - Updated description with anti-cycle and navigation guidance

Usage (stdio): python websearch_tool.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any
from urllib.parse import urlparse

from ddgs import DDGS
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

# Force stdout/stderr to UTF-8 on Windows.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("websearch")

server: Server = Server("websearch")


# ---------------------------------------------------------------------------
# Result hygiene
# ---------------------------------------------------------------------------

DDG_REDIRECT_HOSTS = {
    "duckduckgo.com",
    "links.duckduckgo.com",
    "duckduckgo-static.com",
}


def is_real_result(item: dict) -> bool:
    """Filter out DDG ad-bait and empty stubs."""
    url = (item.get("href") or "").strip()
    title = (item.get("title") or "").strip()
    body = (item.get("body") or "").strip()

    if not url or not title:
        return False
    if len(title) < 3 and len(body) < 10:
        return False
    # Drop DDG-internal redirect/ad URLs.
    try:
        host = urlparse(url).netloc.lower()
        if any(host.endswith(d) for d in DDG_REDIRECT_HOSTS):
            return False
        # /y.js or /l/?... are DDG ad redirects
        path = urlparse(url).path
        if path.startswith(("/y.js", "/l/", "/aclick")):
            return False
    except Exception:
        return False
    return True


def dedupe_by_url(items: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for it in items:
        url = (it.get("href") or "").strip()
        if not url:
            continue
        # Normalize: drop trailing slash, lowercase host
        try:
            p = urlparse(url)
            norm = (p.scheme + "://" + p.netloc.lower() + p.path.rstrip("/")).lower()
        except Exception:
            norm = url.lower()
        if norm in seen:
            continue
        seen.add(norm)
        out.append(it)
    return out


async def _search(query: str, max_results: int, region: str) -> str:
    """DuckDuckGo text search. Returns JSON: {ok, results, warnings} or {ok:false, error}."""
    log.info("web_search query=%r max=%d region=%s", query, max_results, region)
    if not query.strip():
        raise ValueError("Empty query.")
    if not 1 <= max_results <= 20:
        raise ValueError("max_results must be 1..20")

    warnings: list[str] = []

    # Detect known-problematic operators
    has_site = "site:" in query.lower()
    if has_site:
        warnings.append(
            "Query contains 'site:' operator. DuckDuckGo often silently drops "
            "this operator and returns nothing. If results below are empty, "
            "REMOVE the site: operator and filter URLs in your reasoning instead."
        )

    def _sync() -> list[dict[str, Any]]:
        with DDGS() as d:
            return list(d.text(query, region=region, max_results=max_results))

    try:
        raw = await asyncio.to_thread(_sync)
    except Exception as e:
        log.exception("DDG search failed")
        return json.dumps({
            "ok": False,
            "error": f"DuckDuckGo error: {e!s}",
            "query": query,
            "hint": "DDG may be rate-limiting your IP. Wait 30-60s, or try a different query.",
        }, ensure_ascii=False, indent=2)

    # Filter & dedupe
    cleaned = [it for it in raw if is_real_result(it)]
    cleaned = dedupe_by_url(cleaned)

    if not cleaned:
        return json.dumps({
            "ok": False,
            "error": "no usable results from DuckDuckGo",
            "query": query,
            "raw_count": len(raw),
            "warnings": warnings,
            "hint": (
                "DDG returned " + str(len(raw)) + " items but all were empty stubs or ad-redirects. "
                "Possible causes: site: operator dropped (try without it), query too narrow "
                "(broaden to 2-4 keywords), DDG rate-limit (wait 30-60s and try once more). "
                "DO NOT repeat the same query — it will return the same nothing."
            ),
        }, ensure_ascii=False, indent=2)

    results = [
        {
            "title": r.get("title", "").strip(),
            "url": r.get("href", "").strip(),
            "snippet": r.get("body", "").strip(),
        }
        for r in cleaned
    ]

    out = {
        "ok": True,
        "query": query,
        "count": len(results),
        "results": results,
    }
    if warnings:
        out["warnings"] = warnings
    return json.dumps(out, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Tool description (read by the LLM — be specific)
# ---------------------------------------------------------------------------

TOOL_DESCRIPTION = (
    "Search the web via DuckDuckGo. No API key required. "
    "Returns JSON: { ok, query, count, results: [{title, url, snippet}, ...], warnings? } "
    "or { ok: false, error, hint } on failure. "
    "\n\n"
    "USAGE GUIDELINES: "
    "Use SHORT keyword queries (2-5 words). DDG works best with plain keywords, not natural-language sentences. "
    "AVOID the `site:domain.com` operator — DDG often silently drops it and returns nothing. "
    "If you need results from a specific site, search with plain keywords and filter URLs in your reasoning. "
    "Do NOT use quotes \" \" or minus - unless you need exact-match or exclusion specifically. "
    "\n\n"
    "AFTER SEARCH: Snippets are PREVIEWS. They are often truncated, outdated, or auto-generated. "
    "To get real content, pick relevant URLs from results and call fetch_url on them. "
    "fetch_url returns clean page content including links — so you can navigate further from there. "
    "\n\n"
    "ANTI-CYCLE DISCIPLINE: "
    "If you get ok=false with empty results, READ the hint field and CHANGE strategy — don't just rephrase. "
    "Specifically: if the hint says 'site: dropped' — RUN AGAIN WITHOUT site:. "
    "If you got useless results from 2 similar queries — STOP and either tell the user the search isn't working, "
    "or switch tactics (Wayback Machine URL, different search engine, different angle). "
    "Repeating near-identical queries gives near-identical nothing."
)


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="web_search",
            description=TOOL_DESCRIPTION,
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Short keyword query, 2-5 words. Plain text, no operators.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "How many results to return (1-20). Default 8.",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 8,
                    },
                    "region": {
                        "type": "string",
                        "description": (
                            "DDG region code. 'wt-wt' = worldwide (default). "
                            "'ru-ru' biases toward Russian-language results."
                        ),
                        "default": "wt-wt",
                    },
                },
                "required": ["query"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    if name != "web_search":
        return [TextContent(type="text", text=f"ERROR: unknown tool {name!r}")]
    try:
        text = await _search(
            query=arguments["query"],
            max_results=arguments.get("max_results", 8),
            region=arguments.get("region", "wt-wt"),
        )
        return [TextContent(type="text", text=text)]
    except Exception as e:
        log.exception("search failed")
        return [TextContent(type="text", text=f"ERROR: {e!s}")]


async def main() -> None:
    log.info("starting websearch MCP v0.2 (stdio)")
    async with stdio_server() as (read, write):
        await server.run(
            read,
            write,
            InitializationOptions(
                server_name="websearch",
                server_version="0.2.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
