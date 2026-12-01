"""Smoke-тесты для логики format-reminder в parallel_web_invoke.

Не подключается к настоящему MCP — мокаем зависимости как в smoke_test.py.
"""
from __future__ import annotations

import os
import random
import sys
import unittest.mock as mock
from pathlib import Path

# Мокаем mcp и сетевые модули
for m in ["mcp", "mcp.server", "mcp.server.models", "mcp.server.stdio", "mcp.types",
          "httpx", "primp", "trafilatura", "ddgs"]:
    sys.modules[m] = mock.MagicMock()
fake_server = mock.MagicMock()
fake_server.list_tools = lambda: lambda fn: fn
fake_server.call_tool = lambda: lambda fn: fn
sys.modules["mcp.server"].Server = mock.MagicMock(return_value=fake_server)


def make_default_env():
    """Чистое env без флагов напоминаний (default values)."""
    for k in list(os.environ.keys()):
        if k.startswith("PARALLEL_WEB_"):
            del os.environ[k]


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


def reimport_tool():
    """Заново импортирует модуль (чтобы env-флаги переподтянулись)."""
    sys.path.insert(0, str(Path(__file__).parent))
    if "parallel_web_invoke_tool" in sys.modules:
        del sys.modules["parallel_web_invoke_tool"]
    import parallel_web_invoke_tool as pwi  # noqa: E402
    return pwi


def main():
    print("=== format reminder smoke tests ===\n")

    # === Lists are non-empty and len>=10 ===
    print("--- Banks contain >= 10 phrases ---")
    make_default_env()
    pwi = reimport_tool()
    check("PRAISE_LINES has >=10", len(pwi.PRAISE_LINES) >= 10,
          f"len={len(pwi.PRAISE_LINES)}")
    check("SAD_LINES has >=10", len(pwi.SAD_LINES) >= 10,
          f"len={len(pwi.SAD_LINES)}")
    check("PRAISE_LINES are all strings",
          all(isinstance(s, str) and len(s) > 10 for s in pwi.PRAISE_LINES))
    check("SAD_LINES are all strings",
          all(isinstance(s, str) and len(s) > 10 for s in pwi.SAD_LINES))

    # All phrases mention native (the core message)
    p_native = sum(1 for s in pwi.PRAISE_LINES if "native" in s.lower())
    s_native = sum(1 for s in pwi.SAD_LINES if "native" in s.lower())
    check("All praise lines mention 'native'", p_native == len(pwi.PRAISE_LINES),
          f"{p_native}/{len(pwi.PRAISE_LINES)}")
    check("All sad lines mention 'native'", s_native == len(pwi.SAD_LINES),
          f"{s_native}/{len(pwi.SAD_LINES)}")

    # === Default probability = 0.3 ===
    print("\n--- Default probability config ---")
    make_default_env()
    pwi = reimport_tool()
    check("FORMAT_REMIND_ENABLED True by default", pwi.FORMAT_REMIND_ENABLED is True)
    check("FORMAT_REMIND_PROBABILITY ~0.3 by default",
          abs(pwi.FORMAT_REMIND_PROBABILITY - 0.3) < 1e-9,
          f"={pwi.FORMAT_REMIND_PROBABILITY}")

    # === Disabled returns None always ===
    print("\n--- Disabled via env ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_FORMAT"] = "0"
    pwi = reimport_tool()
    check("FORMAT_REMIND_ENABLED False when env=0", pwi.FORMAT_REMIND_ENABLED is False)
    # 1000 attempts should never return a reminder
    seen = sum(1 for _ in range(1000) if pwi._maybe_format_reminder(True) is not None)
    check("0/1000 reminders when disabled (success)", seen == 0, f"got {seen}")
    seen = sum(1 for _ in range(1000) if pwi._maybe_format_reminder(False) is not None)
    check("0/1000 reminders when disabled (fail)", seen == 0, f"got {seen}")

    # === Probability=1.0 — always returns ===
    print("\n--- Probability 1.0 ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_PROBABILITY"] = "1.0"
    pwi = reimport_tool()
    check("FORMAT_REMIND_PROBABILITY=1.0",
          abs(pwi.FORMAT_REMIND_PROBABILITY - 1.0) < 1e-9)
    seen = sum(1 for _ in range(100) if pwi._maybe_format_reminder(True) is not None)
    check("100/100 reminders when prob=1.0 (success)", seen == 100, f"got {seen}")
    seen = sum(1 for _ in range(100) if pwi._maybe_format_reminder(False) is not None)
    check("100/100 reminders when prob=1.0 (fail)", seen == 100, f"got {seen}")

    # === Probability=0.0 — never returns ===
    print("\n--- Probability 0.0 ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_PROBABILITY"] = "0.0"
    pwi = reimport_tool()
    seen = sum(1 for _ in range(1000) if pwi._maybe_format_reminder(True) is not None)
    check("0/1000 reminders when prob=0", seen == 0, f"got {seen}")

    # === Probability ~0.3 — frequency check ===
    print("\n--- Frequency check at default 0.3 ---")
    make_default_env()
    pwi = reimport_tool()
    random.seed(42)  # детерминизм для теста
    n = 10000
    seen = sum(1 for _ in range(n) if pwi._maybe_format_reminder(True) is not None)
    ratio = seen / n
    check("frequency in 0.27..0.33 range at prob=0.3",
          0.27 < ratio < 0.33, f"ratio={ratio:.3f}")

    # === Bank selection: success → praise, fail → sad ===
    print("\n--- Bank selection ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_PROBABILITY"] = "1.0"
    pwi = reimport_tool()
    # 200 успехов — все из PRAISE
    successes = [pwi._maybe_format_reminder(True) for _ in range(200)]
    in_praise = sum(1 for s in successes if s in pwi.PRAISE_LINES)
    in_sad = sum(1 for s in successes if s in pwi.SAD_LINES)
    check("all 200 success-reminders are from PRAISE_LINES", in_praise == 200,
          f"praise={in_praise} sad={in_sad}")
    fails = [pwi._maybe_format_reminder(False) for _ in range(200)]
    in_praise = sum(1 for s in fails if s in pwi.PRAISE_LINES)
    in_sad = sum(1 for s in fails if s in pwi.SAD_LINES)
    check("all 200 fail-reminders are from SAD_LINES", in_sad == 200,
          f"praise={in_praise} sad={in_sad}")

    # === Randomization: with prob=1.0, sample many — expect roughly uniform over bank ===
    print("\n--- Randomization across bank ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_PROBABILITY"] = "1.0"
    pwi = reimport_tool()
    random.seed(123)
    samples = [pwi._maybe_format_reminder(True) for _ in range(1000)]
    distinct = set(samples)
    check("at least 8 out of 10 praise lines seen in 1000 draws",
          len(distinct) >= 8, f"distinct={len(distinct)}")

    # === Custom probability via env ===
    print("\n--- Custom probability via env ---")
    make_default_env()
    os.environ["PARALLEL_WEB_INVOKE_REMIND_PROBABILITY"] = "0.5"
    pwi = reimport_tool()
    check("custom probability 0.5 read from env",
          abs(pwi.FORMAT_REMIND_PROBABILITY - 0.5) < 1e-9)

    print(f"\n{'=' * 50}")
    print(f"PASS: {PASS}    FAIL: {FAIL}")
    print(f"{'=' * 50}")
    return FAIL == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
