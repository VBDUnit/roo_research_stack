#!/usr/bin/env python3
"""
smoke_test.py — изолированный тест parallel_web_invoke без сети и LM Studio.

Проверяет:
  - формула токенов
  - обрезка у гланд
  - кэш read/write/TTL
  - DDG-фильтры
  - DDG-redirect resolver
  - детект content-type
  - валидация входа do_fetch

Запуск:
  cd <INSTALL_DIR>\parallel-web-invoke-mcp
  .\\.venv\\Scripts\\python.exe smoke_test.py

Должен пройти за 1-2 секунды, ничего сетевого не дёргать.
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Подсасываем основной модуль из той же папки
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

import parallel_web_invoke_tool as pwi


PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    mark = "OK  " if cond else "FAIL"
    if cond:
        PASS += 1
    else:
        FAIL += 1
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))


print("=" * 70)
print("parallel_web_invoke smoke test")
print("=" * 70)

print("\n--- TOKEN ESTIMATOR ---")
check("empty -> 0", pwi.estimate_tokens("") == 0)
check("'Hello' -> 1 token (5 EN / 4)", pwi.estimate_tokens("Hello") == 1)
check("'Привет' -> 3 tokens (6 RU / 2)", pwi.estimate_tokens("Привет") == 3)
check("'12345' -> 1 token (5 num / 3 = 1)", pwi.estimate_tokens("12345") == 1)
n = pwi.estimate_tokens("Hello world, 12345!")
check(f"mixed text -> {n} tokens (sane range 4-8)", 4 <= n <= 8, f"got {n}")
# Big realistic text
big = "Russian cybersecurity market reached 314 billion RUB in 2024." * 100
n = pwi.estimate_tokens(big)
expected_low = len(big) // 10
expected_high = len(big) // 2
check(
    f"big realistic ({len(big)} chars) -> {n} tokens",
    expected_low < n < expected_high,
    f"plausible range {expected_low}-{expected_high}",
)

print("\n--- TRUNCATE AT GILLS ---")
text = "a" * 1000  # ~250 EN-tokens
trimmed, was, orig = pwi.truncate_at_gills(text, 100)
check("trims when exceeds limit", was)
check("marker present in trimmed text", "[... omitted" in trimmed)
check("original token estimate is sane", 200 <= orig <= 300, f"got {orig}")
check("trimmed result smaller than original", len(trimmed) < len(text))

t, was, _ = pwi.truncate_at_gills("Hello world", 100)
check("does NOT trim when below limit", not was)
check("returns text unchanged when below limit", t == "Hello world")

print("\n--- CACHE READ/WRITE/TTL ---")
url = "https://smoke-test.example/cache-check"
content = "test content here\nmultiple lines\nwith numbers 42 and 1000"
pwi.write_cache(url, content, "html")
got, meta = pwi.read_cache(url)
check("write+read roundtrip", got == content)
check("meta has expected keys", meta and "fetched_at" in meta and "url" in meta)
check("meta.url matches", meta and meta.get("url") == url)
check("meta has size_tokens_est", meta and "size_tokens_est" in meta)

# имитируем устаревший кэш
mp = pwi.cache_meta_path(pwi.cache_path_for_url(url))
data = json.loads(mp.read_text())
data["fetched_at"] = time.time() - (pwi.CACHE_TTL_SECONDS + 1000)
mp.write_text(json.dumps(data))
got, _ = pwi.read_cache(url)
check("stale cache returns None", got is None)

# cleanup
os.unlink(pwi.cache_path_for_url(url))
os.unlink(mp)
check("cleanup succeeded", True)

print("\n--- DDG FILTERS ---")
ok, _ = pwi.is_real_ddg_result(
    {"href": "https://example.com", "title": "Real Page", "body": "Some content"}
)
check("real result kept", ok)

ok, reason = pwi.is_real_ddg_result(
    {"href": "https://duckduckgo.com/l/?uddg=...", "title": "Ad", "body": ""}
)
check("DDG redirect filtered", not ok)

ok, _ = pwi.is_real_ddg_result({"href": "", "title": ""})
check("empty result filtered", not ok)

check("pinterest is low-value", pwi.is_low_value_host("https://pinterest.com/foo"))
check("tiktok is low-value", pwi.is_low_value_host("https://www.tiktok.com/x"))
check("normal site is NOT low-value", not pwi.is_low_value_host("https://tadviser.ru/"))

print("\n--- DDG REDIRECT RESOLVER ---")
url = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpath"
resolved, notes = pwi.resolve_ddg_redirect(url)
check("unwraps DDG redirect", resolved == "https://example.com/path")
check("logs unwrap in notes", any("unwrapped" in n for n in notes))

resolved, _ = pwi.resolve_ddg_redirect("https://example.com")
check("leaves non-redirect alone", resolved == "https://example.com")

print("\n--- CONTENT TYPE DETECT ---")
check("PDF magic", pwi.detect_content_type(b"%PDF-1.4 obj", "", "") == "pdf")
check(
    "HTML body heuristic",
    pwi.detect_content_type(b"<!DOCTYPE html><html>", "", "") == "html",
)
check(
    "JSON content-type",
    pwi.detect_content_type(b'{"x":1}', "application/json", "") == "json",
)
check("plain text", pwi.detect_content_type(b"just text here", "", "") == "text")

print("\n--- VALIDATION в do_fetch ---")


async def _run_validation_tests():
    cases = [
        ("not a list", "ctx", "must be an array"),
        ([], "ctx", "is empty"),
        ([{"type": "url", "url": "https://x.com"}] * 10, "ctx", "too many items"),
        ([{"type": "weird"}], "ctx", "unknown type"),
        ([{"type": "url", "url": "ftp://x.com"}], "ctx", "invalid url"),
        ([{"type": "search", "query": ""}], "ctx", "empty 'query'"),
        ([{"type": "url", "url": ""}], "ctx", "empty 'url'"),
    ]
    for items, ctx, expected_msg in cases:
        r = await pwi.do_fetch(items, ctx)
        check(
            f"validation: {expected_msg!r}",
            expected_msg in r,
            f"got: {r[:80]!r}",
        )


asyncio.run(_run_validation_tests())

print("\n" + "=" * 70)
print(f"PASS: {PASS}    FAIL: {FAIL}")
print("=" * 70)
sys.exit(0 if FAIL == 0 else 1)
