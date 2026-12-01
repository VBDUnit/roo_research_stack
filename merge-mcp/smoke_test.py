"""Smoke-тесты merge_files MCP — без сети, без модели."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest.mock as mock
from pathlib import Path

# Mock mcp imports чтобы можно было импортировать сам модуль
for m in ["mcp", "mcp.server", "mcp.server.models", "mcp.server.stdio", "mcp.types"]:
    sys.modules[m] = mock.MagicMock()
fake_server = mock.MagicMock()
fake_server.list_tools = lambda: lambda fn: fn
fake_server.call_tool = lambda: lambda fn: fn
sys.modules["mcp.server"].Server = mock.MagicMock(return_value=fake_server)

sys.path.insert(0, str(Path(__file__).parent))
import merge_files_tool as mf  # noqa: E402


PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    mark = "OK  " if cond else "FAIL"
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")
    if cond:
        PASS += 1
    else:
        FAIL += 1


def run_async(coro):
    return asyncio.run(coro)


def main():
    print("=== merge_files smoke tests ===\n")

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)

        # === Базовое слияние двух файлов ===
        print("--- Basic two-file merge ---")
        f1 = td / "a.md"
        f2 = td / "b.md"
        f1.write_text("# Part A\nContent A.", encoding="utf-8")
        f2.write_text("# Part B\nContent B.", encoding="utf-8")
        out = td / "merged.md"

        res = run_async(mf.do_merge([str(f1), str(f2)], str(out), None))
        check("ok=True", res["ok"])
        check("output exists", out.exists())
        check("files_merged count", len(res["files_merged"]) == 2)
        check("no files skipped", len(res["files_skipped"]) == 0)
        content = out.read_text(encoding="utf-8")
        check("contains A", "Content A." in content)
        check("contains B", "Content B." in content)
        check("contains separator", "---" in content)

        # === Кастомный separator ===
        print("\n--- Custom separator ---")
        out2 = td / "merged2.md"
        res = run_async(mf.do_merge([str(f1), str(f2)], str(out2), "\n[BREAK]\n"))
        check("custom sep ok", res["ok"])
        content = out2.read_text(encoding="utf-8")
        check("custom sep used", "[BREAK]" in content)
        check("no default sep", "---" not in content)

        # === Один файл — separator не появляется ===
        print("\n--- Single file ---")
        out3 = td / "single.md"
        res = run_async(mf.do_merge([str(f1)], str(out3), None))
        check("single ok", res["ok"])
        check("single no sep", "---" not in out3.read_text(encoding="utf-8"))

        # === Пропуск отсутствующего файла ===
        print("\n--- Missing file (should skip, not fail) ---")
        out4 = td / "skipped.md"
        ghost = td / "ghost.md"
        res = run_async(mf.do_merge([str(f1), str(ghost), str(f2)], str(out4), None))
        check("ok=True despite missing", res["ok"])
        check("2 merged", len(res["files_merged"]) == 2)
        check("1 skipped", len(res["files_skipped"]) == 1)
        check("skip reason mentions not found", "not found" in res["files_skipped"][0]["reason"])
        check("warning emitted", any("not found" in w for w in res["warnings"]))

        # === Все файлы отсутствуют — ok=False ===
        print("\n--- All files missing ---")
        out5 = td / "all-missing.md"
        res = run_async(mf.do_merge([str(td / "x.md"), str(td / "y.md")], str(out5), None))
        check("ok=False", not res["ok"])
        check("error mentions all missing", "no input files" in res.get("error", ""))
        check("output file NOT created", not out5.exists())

        # === Пустой files список ===
        print("\n--- Empty files list ---")
        res = run_async(mf.do_merge([], str(td / "empty.md"), None))
        check("ok=False on empty", not res["ok"])
        check("error mentions non-empty", "non-empty" in res.get("error", ""))

        # === Авто-генерация имени когда output_path не задан ===
        print("\n--- Auto-generated output path ---")
        out_dir = td / "auto"
        out_dir.mkdir()
        part1 = out_dir / "part-01.md"
        part1.write_text("first", encoding="utf-8")
        res = run_async(mf.do_merge([str(part1)], "", None))
        check("ok with empty output_path", res["ok"])
        check("auto-generated path mentioned in warnings",
              any("auto-generated" in w for w in res["warnings"]))
        # output_path должен существовать
        check("auto output exists", Path(res["output_path"]).exists())

        # === Авто-генерация имени когда output_path = None ===
        print("\n--- output_path None ---")
        res = run_async(mf.do_merge([str(part1)], None, None))
        check("ok with None output_path", res["ok"])
        check("notes mention auto path", any("auto-corrected" in n for n in res["notes"]))

        # === Запрещённые Windows символы ===
        print("\n--- Invalid Windows characters in filename ---")
        bad_path = str(td / "bad:file?<name>.md")
        res = run_async(mf.do_merge([str(f1)], bad_path, None))
        check("ok despite invalid chars", res["ok"])
        check("output path sanitized (no colon in name)",
              ":" not in Path(res["output_path"]).name)
        check("output path sanitized (no ?)",
              "?" not in Path(res["output_path"]).name)
        check("warning about invalid chars",
              any("invalid characters" in w for w in res["warnings"]))
        check("sanitized file actually exists", Path(res["output_path"]).exists())

        # === Отсутствие расширения у output ===
        print("\n--- Missing extension ---")
        no_ext = str(td / "no_extension_name")
        res = run_async(mf.do_merge([str(f1)], no_ext, None))
        check("extension added", res["output_path"].endswith(".md"))
        check("warning about extension",
              any("extension" in w for w in res["warnings"]))

        # === Создание родительской директории ===
        print("\n--- Create parent directory ---")
        nested = td / "new" / "deeper" / "result.md"
        res = run_async(mf.do_merge([str(f1)], str(nested), None))
        check("nested ok", res["ok"])
        check("nested file exists", nested.exists())

        # === UTF-8 контент с русским ===
        print("\n--- UTF-8 / Russian content ---")
        ru_file = td / "russian.md"
        ru_file.write_text("# Часть 1\n\nТекст на русском.", encoding="utf-8")
        out_ru = td / "merged-ru.md"
        res = run_async(mf.do_merge([str(ru_file)], str(out_ru), None))
        check("russian ok", res["ok"])
        check("russian content preserved",
              "русском" in out_ru.read_text(encoding="utf-8"))

        # === Порядок файлов сохраняется ===
        print("\n--- File order preserved ---")
        for i in range(3):
            (td / f"ord-{i}.md").write_text(f"ITEM-{i}", encoding="utf-8")
        out_ord = td / "ordered.md"
        # подаём в обратном порядке
        res = run_async(mf.do_merge(
            [str(td / "ord-2.md"), str(td / "ord-0.md"), str(td / "ord-1.md")],
            str(out_ord),
            None,
        ))
        content = out_ord.read_text(encoding="utf-8")
        # ITEM-2 должен встретиться раньше ITEM-0
        idx2 = content.find("ITEM-2")
        idx0 = content.find("ITEM-0")
        idx1 = content.find("ITEM-1")
        check("order respected: ITEM-2 first", idx2 < idx0 and idx2 < idx1)
        check("order respected: ITEM-0 second", idx0 < idx1)

        # === non-string entries в files ===
        print("\n--- Non-string entry in files ---")
        res = run_async(mf.do_merge([str(f1), 42, str(f2)], str(td / "mixed.md"), None))
        check("ok despite bad entry", res["ok"])
        check("bad entry skipped",
              any(s.get("reason") == "not a string" for s in res["files_skipped"]))

    print(f"\n{'=' * 50}")
    print(f"PASS: {PASS}    FAIL: {FAIL}")
    print(f"{'=' * 50}")
    return FAIL == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
