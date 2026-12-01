#!/usr/bin/env python3
"""
test_cli.py — ручной запуск parallel_web_invoke без Roo и без MCP.

Импортирует тул как обычный модуль и зовёт do_fetch() напрямую. Делает реальные
HTTP-запросы и реальный DDG. Если LM Studio недоступна или выключена — саммари
не делается, всё уйдёт в кэш с пометкой.

Использование:
  cd <INSTALL_DIR>\parallel-web-invoke-mcp

  # одиночный URL
  .\\.venv\\Scripts\\python.exe test_cli.py --url https://ru.wikipedia.org/wiki/RTX_5090

  # одиночный search
  .\\.venv\\Scripts\\python.exe test_cli.py --search "RTX 5090 review 2026"

  # несколько items сразу (комбо)
  .\\.venv\\Scripts\\python.exe test_cli.py --url https://example.com --search "test query"

  # из готового JSON-файла (для повторяемости теста)
  .\\.venv\\Scripts\\python.exe test_cli.py --json test_inputs/basic.json

  # с явным контекстом для саммари
  .\\.venv\\Scripts\\python.exe test_cli.py --url https://big-page.example/ --context "looking for: market size"

Опции:
  --quiet            не печатать сам контент, только статистику
  --save-output X    сохранить полный результат в файл X
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

import parallel_web_invoke_tool as pwi


def parse_args():
    p = argparse.ArgumentParser(
        description="Manual CLI for parallel_web_invoke",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--url",
        action="append",
        default=[],
        help="Add a URL item (can repeat)",
    )
    p.add_argument(
        "--search",
        action="append",
        default=[],
        help="Add a search item (can repeat)",
    )
    p.add_argument(
        "--json",
        help="Load items from JSON file (must contain {items:[...], context:'...'})",
    )
    p.add_argument(
        "--context",
        default="manual CLI test, looking for: anything relevant",
        help="Context string for the tool (used by summarizer if invoked)",
    )
    p.add_argument(
        "--quiet",
        action="store_true",
        help="Don't print full content, only stats",
    )
    p.add_argument(
        "--save-output",
        help="Save the full result markdown to this file",
    )
    p.add_argument(
        "--no-sounds",
        action="store_true",
        help="Disable beeps even on Windows",
    )
    return p.parse_args()


async def run(items, context, quiet, save_path):
    print("=" * 70, file=sys.stderr)
    print(f"Running parallel_web_invoke with {len(items)} items", file=sys.stderr)
    print(f"Context: {context!r}", file=sys.stderr)
    for i, it in enumerate(items):
        label = it.get("query") or it.get("url") or "?"
        print(f"  [{i}] {it['type']:6s} {label}", file=sys.stderr)
    print("=" * 70, file=sys.stderr)

    start = time.time()
    result = await pwi.do_fetch(items, context)
    elapsed = time.time() - start

    print("", file=sys.stderr)
    print("=" * 70, file=sys.stderr)
    print(f"DONE in {elapsed:.1f}s", file=sys.stderr)
    print(f"Result: {len(result)} chars, ~{pwi.estimate_tokens(result)} tokens", file=sys.stderr)

    # quick stats
    ok_count = result.count("**result: ok**")
    fail_count = result.count("**result: fail**")
    summaries = result.count("_[summarized from")
    print(f"  - ok blocks:        {ok_count}", file=sys.stderr)
    print(f"  - fail blocks:      {fail_count}", file=sys.stderr)
    print(f"  - summarized:       {summaries}", file=sys.stderr)
    print("=" * 70, file=sys.stderr)

    if save_path:
        Path(save_path).write_text(result, encoding="utf-8")
        print(f"saved full output to {save_path}", file=sys.stderr)

    if not quiet:
        print("")
        print(result)


def main():
    args = parse_args()

    if args.no_sounds:
        pwi.SOUNDS_ENABLED = False

    items = []
    context = args.context

    if args.json:
        data = json.loads(Path(args.json).read_text(encoding="utf-8"))
        items = data.get("items", [])
        context = data.get("context", context)
    else:
        for u in args.url:
            items.append({"type": "url", "url": u})
        for q in args.search:
            items.append({"type": "search", "query": q})

    if not items:
        print("ERROR: no items provided (--url, --search, or --json required)", file=sys.stderr)
        sys.exit(1)

    asyncio.run(run(items, context, args.quiet, args.save_output))


if __name__ == "__main__":
    main()
