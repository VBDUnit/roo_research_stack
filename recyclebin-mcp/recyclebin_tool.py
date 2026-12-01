#!/usr/bin/env python3
"""
recyclebin v0.1 - minimal MCP server for Roo Code / LM Studio.

Provides ONE tool: move_to_trash.

Sends a file or folder to the OS recycle bin (NOT permanent delete), and ONLY
within a hard-configured allowed root directory. Any path outside that root is
refused. This is a structural safety constraint (poka-yoke): the model cannot
delete arbitrary files even if instructed to, because the server physically
refuses paths outside ALLOWED_ROOT.

Configuration:
  The allowed root is read from env var RECYCLEBIN_ROOT.
  If unset, defaults to <user home>/Documents/research-tmp.
  The server will create the root if it does not exist.

Usage (stdio): RECYCLEBIN_ROOT=C:\\path python recyclebin_tool.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from send2trash import send2trash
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
log = logging.getLogger("recyclebin")

server: Server = Server("recyclebin")


# ---------------------------------------------------------------------------
# Allowed root - the hard structural constraint
# ---------------------------------------------------------------------------

def _resolve_allowed_root() -> Path:
    env = os.environ.get("RECYCLEBIN_ROOT", "").strip()
    if env:
        root = Path(env)
    else:
        root = Path.home() / "Documents" / "research-tmp"
    root = root.expanduser()
    # We intentionally do NOT resolve symlinks of the root itself beyond
    # absolute+normcase, so the configured location is taken as-is.
    try:
        root.mkdir(parents=True, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        log.error("could not create allowed root %s: %s", root, e)
    return root.absolute()


ALLOWED_ROOT: Path = _resolve_allowed_root()
log.info("recyclebin allowed root: %s", ALLOWED_ROOT)


def _is_inside_allowed_root(target: Path) -> bool:
    """
    True only if `target` is the allowed root itself or strictly inside it.

    Uses os.path.normcase + commonpath to defend against '..' traversal,
    case tricks on Windows, and absolute paths pointing elsewhere.
    """
    try:
        t = Path(os.path.normpath(target.absolute()))
        root = Path(os.path.normpath(ALLOWED_ROOT))
        t_n = os.path.normcase(str(t))
        root_n = os.path.normcase(str(root))
        if t_n == root_n:
            # Refuse deleting the root directory itself.
            return False
        common = os.path.normcase(os.path.commonpath([t_n, root_n]))
        return common == root_n
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Core operation
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Whitelist-based directory content check.
#
# When the target is a DIRECTORY (e.g. a research-tmp/<topic>/ work folder),
# we want to refuse the operation if the folder contains files that don't look
# like our intermediate artifacts. The point is to catch the case where the
# final report was mistakenly saved INTO the work folder instead of the
# workspace root - if we trash the folder blindly, the final report is lost
# in the recycle bin together with the intermediate notes.
#
# Allowed inside a research work folder:
#   - subtopic-*.md           (search subagent outputs)
#   - batch-*.md              (synthesis batch files)
#   - slice-*.md              (synthesis slice files)
#   - _plan.md                (orchestrator plan)
#   - fetch-cache/            (future: v8 parallel_web_invoke cache directory)
#
# Anything else at the top level of the folder -> refuse with a clear reason.
# This applies ONLY to directories. Single-file move_to_trash is unaffected.
# ---------------------------------------------------------------------------

_ALLOWED_FILE_PATTERNS: tuple[str, ...] = (
    "subtopic-*.md",
    "batch-*.md",
    "slice-*.md",
    "_plan.md",
)
_ALLOWED_DIR_NAMES: frozenset[str] = frozenset({"fetch-cache"})


def _check_directory_whitelist(target: Path) -> tuple[bool, str | None]:
    """Return (ok, reason_if_not_ok). Only meaningful for directories.

    A directory is safe to trash only if every direct child matches the
    allowed patterns. Subdirectories of allowed directories (e.g. arbitrary
    files inside fetch-cache/) are not checked recursively - we only care
    about unexpected items at the top level of the work folder.
    """
    try:
        entries = list(target.iterdir())
    except OSError as e:
        return False, f"cannot list directory: {e!s}"

    for entry in entries:
        name = entry.name
        if entry.is_dir():
            if name in _ALLOWED_DIR_NAMES:
                continue
            return False, (
                f"unexpected subdirectory '{name}' inside folder "
                f"(allowed: {sorted(_ALLOWED_DIR_NAMES)})"
            )
        # It's a file (or symlink to file).
        if any(entry.match(pat) for pat in _ALLOWED_FILE_PATTERNS):
            continue
        return False, (
            f"unexpected file '{name}' inside folder. Allowed patterns: "
            f"{list(_ALLOWED_FILE_PATTERNS)}. This is likely a final report "
            f"saved to the wrong location. Move it out of this folder first, "
            f"then retry."
        )

    return True, None


def _move_to_trash(path_str: str) -> str:
    raw = (path_str or "").strip()
    if not raw:
        return json.dumps(
            {"ok": False, "error": "empty path", "allowed_root": str(ALLOWED_ROOT)},
            ensure_ascii=False,
        )

    target = Path(raw).expanduser()

    # Existence check first - gives a clearer error than a permission refusal.
    if not target.exists():
        return json.dumps(
            {
                "ok": False,
                "error": "path does not exist",
                "path": str(target),
                "allowed_root": str(ALLOWED_ROOT),
            },
            ensure_ascii=False,
        )

    # The hard structural constraint.
    if not _is_inside_allowed_root(target):
        return json.dumps(
            {
                "ok": False,
                "error": (
                    "refused: path is outside the allowed root. "
                    "This tool can only delete inside the configured research "
                    "directory."
                ),
                "path": str(target.absolute()),
                "allowed_root": str(ALLOWED_ROOT),
            },
            ensure_ascii=False,
        )

    # Second structural constraint: when trashing a DIRECTORY, all its direct
    # children must match known intermediate-file patterns. This catches the
    # case where the final report was saved into the work folder by mistake,
    # which would otherwise send the report to the recycle bin along with the
    # intermediate notes.
    if target.is_dir():
        ok, reason = _check_directory_whitelist(target)
        if not ok:
            return json.dumps(
                {
                    "ok": False,
                    "error": f"refused: {reason}",
                    "path": str(target.absolute()),
                    "allowed_root": str(ALLOWED_ROOT),
                    "allowed_patterns": list(_ALLOWED_FILE_PATTERNS),
                    "allowed_subdirs": sorted(_ALLOWED_DIR_NAMES),
                },
                ensure_ascii=False,
            )

    try:
        send2trash(str(target.absolute()))
    except Exception as e:  # noqa: BLE001
        log.exception("send2trash failed")
        return json.dumps(
            {
                "ok": False,
                "error": f"send2trash failed: {e!s}",
                "path": str(target.absolute()),
                "allowed_root": str(ALLOWED_ROOT),
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "ok": True,
            "trashed": str(target.absolute()),
            "note": "moved to OS recycle bin - recoverable from there",
            "allowed_root": str(ALLOWED_ROOT),
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------

TOOL_DESCRIPTION = (
    "Move a file or folder to the OS recycle bin (trash). This is NOT a "
    "permanent delete - the item stays recoverable from the recycle bin.\n\n"
    "HARD CONSTRAINT 1 (location): this tool can ONLY delete items inside "
    "one pre-configured research directory. Any path outside it is refused "
    "with ok:false. You cannot delete arbitrary files with this tool.\n\n"
    "HARD CONSTRAINT 2 (folder contents): when trashing a DIRECTORY, every "
    "direct child must match one of the allowed intermediate-file patterns: "
    "subtopic-*.md, batch-*.md, slice-*.md, _plan.md, or the fetch-cache/ "
    "subdirectory. Any unexpected file (typically a final report saved by "
    "mistake into the work folder) causes ok:false with an error explaining "
    "which file is in the way. Move that file out, then retry. This guards "
    "against accidentally trashing final reports along with intermediates.\n\n"
    "Typical use: at the end of a research run, move the temporary working "
    "folder (with intermediate per-subtopic notes) to trash, so the workspace "
    "stays clean but the notes remain recoverable if needed.\n\n"
    "Returns JSON: {ok:true, trashed, allowed_root} on success, or "
    "{ok:false, error, allowed_root, ...} on refusal/failure. If you get "
    "ok:false with 'outside the allowed root' or 'unexpected file/subdirectory' "
    "- read the error, address the cause, then retry. Do not blindly retry the "
    "same call."
)


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="move_to_trash",
            description=TOOL_DESCRIPTION,
            inputSchema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Absolute path to the file or folder to send to "
                            "the recycle bin. Must be inside the configured "
                            "research directory."
                        ),
                    },
                },
                "required": ["path"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    if name != "move_to_trash":
        return [TextContent(type="text", text=f"ERROR: unknown tool {name!r}")]
    try:
        text = _move_to_trash(arguments.get("path", ""))
        return [TextContent(type="text", text=text)]
    except Exception as e:  # noqa: BLE001
        log.exception("move_to_trash failed")
        return [TextContent(type="text", text=f"ERROR: {e!s}")]


async def main() -> None:
    log.info("starting recyclebin MCP v0.1 (stdio)")
    async with stdio_server() as (read, write):
        await server.run(
            read,
            write,
            InitializationOptions(
                server_name="recyclebin",
                server_version="0.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
