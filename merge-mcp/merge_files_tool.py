#!/usr/bin/env python3
"""merge_files MCP — простой склейщик файлов без участия модели.

Один tool: merge_files(files, output_path, separator?).

Алгоритм:
 1. Читает каждый файл из files по порядку.
 2. Склеивает через separator (по умолчанию "\n\n---\n\n").
 3. Записывает в output_path.

Автокоррекции (модель может налажать — тул сам разрулит и вернёт notes):
 - Если output_path не указан или пуст — генерит автоматически из имени
   первого входного файла плюс суффикс "-merged".
 - Если в имени файла есть запрещённые Windows-символы (< > : " | ? *) —
   заменяет на "_".
 - Если файл из списка не существует — пропускает с warning'ом (не фейлит
   всю операцию).
 - Если все файлы из списка отсутствуют — возвращает ok:false с понятным
   объяснением.

Возврат — JSON-строка с {ok, output_path, files_merged, files_skipped,
total_size_bytes, warnings, notes}.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from pathlib import Path

from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

# UTF-8 на Windows.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("merge_files")

DEFAULT_SEPARATOR = "\n\n---\n\n"

# Windows-запрещённые символы в путях. Косая черта и обратная косая — это
# разделители каталогов, их трогать не надо.
WINDOWS_INVALID = re.compile(r'[<>:"|?*\x00-\x1f]')


def _sanitize_filename(name: str) -> tuple[str, list[str]]:
    """Заменяет невалидные Windows-символы в IMENI ФАЙЛА (не в полном пути).

    Возвращает (sanitized_name, warnings_list).
    """
    warnings: list[str] = []
    if not name:
        return name, warnings
    original = name
    sanitized = WINDOWS_INVALID.sub("_", name)
    # Лидирующие/трейлинг пробелы и точки на Windows тоже невалидны
    sanitized = sanitized.strip(" .")
    if sanitized != original:
        warnings.append(
            f"output filename contained invalid characters; "
            f"replaced with '_': '{original}' -> '{sanitized}'"
        )
    return sanitized, warnings


def _sanitize_output_path(output_path: str | None, first_input: str | None) -> tuple[str, list[str]]:
    """Подготавливает итоговый путь.

    - Если output_path пуст — генерит из имени первого входного файла.
    - Очищает имя файла (не каталоги) от запрещённых Windows-символов.

    Возвращает (clean_path, warnings).
    """
    warnings: list[str] = []

    if not output_path or not output_path.strip():
        if not first_input:
            return "merged.md", [
                "no output_path given and no input files to derive a name; "
                "using 'merged.md' in current directory",
            ]
        p = Path(first_input)
        stem = p.stem
        # убираем хвост "-part-NN" если есть — типичный паттерн
        stem = re.sub(r"-?part-?\d+$", "", stem)
        stem = re.sub(r"-?\d+$", "", stem) or "merged"
        suggested = f"{stem}-merged{p.suffix or '.md'}"
        warnings.append(
            f"output_path was not provided; auto-generated '{suggested}' "
            f"from first input file"
        )
        return suggested, warnings

    p = Path(output_path)
    parent = p.parent
    name = p.name

    clean_name, name_warnings = _sanitize_filename(name)
    warnings.extend(name_warnings)

    if not clean_name:
        # имя превратилось в пустоту после очистки
        warnings.append(
            "output filename became empty after sanitization; "
            "using 'merged.md'"
        )
        clean_name = "merged.md"

    if not clean_name.lower().endswith((".md", ".markdown", ".txt")):
        # модель забыла расширение
        warnings.append(
            f"output filename had no .md/.txt extension; adding .md: "
            f"'{clean_name}' -> '{clean_name}.md'"
        )
        clean_name = clean_name + ".md"

    return str(parent / clean_name), warnings


async def do_merge(
    files: list[str],
    output_path: str | None,
    separator: str | None,
) -> dict:
    """Склеивает файлы в один. Возвращает результат как dict."""
    warnings: list[str] = []
    notes: list[str] = []

    if not isinstance(files, list) or not files:
        return {
            "ok": False,
            "error": "'files' must be a non-empty list of paths",
            "warnings": warnings,
            "notes": notes,
        }

    # Используем дефолтный сепаратор если не указан
    sep = separator if separator is not None else DEFAULT_SEPARATOR

    # Подготавливаем выходной путь
    clean_output, out_warnings = _sanitize_output_path(
        output_path, files[0] if files else None
    )
    warnings.extend(out_warnings)
    if out_warnings:
        notes.append(f"output path auto-corrected to: {clean_output}")

    # Создаём родительскую директорию если её нет
    out_p = Path(clean_output)
    try:
        out_p.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return {
            "ok": False,
            "error": f"cannot create output directory '{out_p.parent}': {e}",
            "warnings": warnings,
            "notes": notes,
        }

    # Читаем файлы по порядку
    pieces: list[str] = []
    files_merged: list[str] = []
    files_skipped: list[dict] = []

    for f in files:
        if not isinstance(f, str):
            warnings.append(f"non-string entry in 'files', skipped: {f!r}")
            files_skipped.append({"path": str(f), "reason": "not a string"})
            continue

        p = Path(f)
        if not p.exists():
            warnings.append(f"input file not found, skipped: {f}")
            files_skipped.append({"path": f, "reason": "file not found"})
            continue
        if not p.is_file():
            warnings.append(f"input path is not a regular file, skipped: {f}")
            files_skipped.append({"path": f, "reason": "not a file"})
            continue

        try:
            content = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            # Попытка с заменой ошибок — лучше частичное, чем падение
            content = p.read_text(encoding="utf-8", errors="replace")
            warnings.append(
                f"input file had encoding issues, decoded with replacement: {f}"
            )
        except Exception as e:
            warnings.append(f"cannot read input file '{f}': {e}")
            files_skipped.append({"path": f, "reason": f"read error: {e}"})
            continue

        pieces.append(content)
        files_merged.append(f)

    if not pieces:
        return {
            "ok": False,
            "error": "no input files could be read (all missing or unreadable)",
            "files_skipped": files_skipped,
            "warnings": warnings,
            "notes": notes,
        }

    # Склеиваем
    merged = sep.join(pieces)

    try:
        out_p.write_text(merged, encoding="utf-8")
    except Exception as e:
        return {
            "ok": False,
            "error": f"cannot write output file '{out_p}': {e}",
            "files_merged": files_merged,
            "warnings": warnings,
            "notes": notes,
        }

    size_bytes = out_p.stat().st_size
    notes.append(
        f"merged {len(files_merged)} file(s) into {out_p} "
        f"({size_bytes} bytes, separator length {len(sep)})"
    )
    if files_skipped:
        notes.append(
            f"{len(files_skipped)} file(s) skipped — see 'files_skipped' list"
        )

    return {
        "ok": True,
        "output_path": str(out_p),
        "files_merged": files_merged,
        "files_skipped": files_skipped,
        "total_size_bytes": size_bytes,
        "warnings": warnings,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# MCP server boilerplate
# ---------------------------------------------------------------------------

server = Server("merge_files")


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="merge_files",
            description=(
                "Concatenate a list of text files into one in the order given. "
                "Pure algorithmic merge — no LLM involved. Files are joined with "
                "a configurable separator (default: blank line + '---' + blank line). "
                "\n\nAuto-corrections (the tool tells you what it changed in 'notes'/'warnings'):"
                "\n- Missing/empty output_path: auto-generated from the first input file."
                "\n- Invalid Windows filename characters (< > : \" | ? *): replaced with '_'."
                "\n- Missing .md/.txt extension on output: '.md' appended."
                "\n- Input files that don't exist: skipped with a warning (not a hard failure)."
                "\n- If all inputs are missing/unreadable: returns ok=false with an error."
                "\n\nReturns a JSON object with: ok, output_path, files_merged, "
                "files_skipped (list of {path, reason}), total_size_bytes, "
                "warnings (string list), notes (string list)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Ordered list of file paths to concatenate. "
                            "Files are joined IN THIS ORDER. Missing files are "
                            "skipped with a warning."
                        ),
                        "minItems": 1,
                    },
                    "output_path": {
                        "type": "string",
                        "description": (
                            "Path to the output file. If empty or missing, "
                            "auto-generated from the first input filename. "
                            "Invalid Windows characters in the filename will be "
                            "replaced with '_'."
                        ),
                    },
                    "separator": {
                        "type": "string",
                        "description": (
                            "String inserted between files. Default: "
                            "'\\n\\n---\\n\\n' (blank line, horizontal rule, blank line)."
                        ),
                    },
                },
                "required": ["files"],
            },
        )
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    if name != "merge_files":
        return [TextContent(type="text", text=json.dumps({
            "ok": False,
            "error": f"unknown tool: {name}",
        }))]

    files = arguments.get("files", [])
    output_path = arguments.get("output_path")
    separator = arguments.get("separator")

    log.info(
        "merge_files called: %d files, output=%s",
        len(files) if isinstance(files, list) else "?",
        output_path or "(auto)",
    )

    result = await do_merge(files, output_path, separator)
    return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))]


async def main() -> None:
    log.info("=" * 60)
    log.info("merge_files MCP v0.1 starting")
    log.info("=" * 60)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="merge_files",
                server_version="0.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
