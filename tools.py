"""
tools.py — The four tools BugHunter can invoke.

Every tool is wrapped with a Sentry span so it appears as a child span
under the parent LLM call in the trace waterfall.  The span operation uses
the "ai.tool.call" convention so Sentry's AI Agents dashboard picks it up.

Tools:
  run_code        — Execute a Python snippet in a sandboxed subprocess
  search_docs     — Keyword-search a small built-in error knowledge-base
  analyze_error   — Parse a traceback and return structured diagnostics
  suggest_fix     — Apply a simple heuristic patch to common mistakes
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import textwrap
import time
from typing import Any

import sentry_sdk


# ---------------------------------------------------------------------------
# Helper: wrap every tool call in an "ai.tool.call" span
# ---------------------------------------------------------------------------

def _tool_span(tool_name: str, inputs: dict[str, Any]):
    """Context-manager that opens an ai.tool.call span with inputs attached.

    sentry-sdk 3.x API: start_span(name, attributes) — 'op' is set via
    the special 'sentry.op' attribute key.
    """
    return sentry_sdk.start_span(
        name=tool_name,
        attributes={
            "sentry.op": "ai.tool.call",
            "ai.tool.name": tool_name,
            "ai.tool.input": str(inputs),
        },
    )


# ---------------------------------------------------------------------------
# Tool 1 — run_code
# ---------------------------------------------------------------------------

def run_code(code: str, timeout: int = 10) -> dict[str, Any]:
    """
    Execute *code* in an isolated subprocess and return stdout, stderr, and
    the exit code.  The agent uses this to reproduce the bug it is debugging.

    Intentional failure surface:
      - Syntax errors are caught before execution and reported cleanly.
      - Timeout fires after *timeout* seconds so a runaway loop doesn't hang
        the agent.  When this happens the trace shows a long tool span, which
        is exactly the kind of waste Sentry helps you spot.
    """
    with _tool_span("run_code", {"code_length": len(code), "timeout": timeout}) as span:
        start = time.perf_counter()

        # Lightweight syntax check before we pay subprocess overhead
        try:
            ast.parse(code)
        except SyntaxError as exc:
            elapsed = time.perf_counter() - start
            span.set_attribute("ai.tool.output", f"SyntaxError: {exc}")
            span.set_attribute("ai.tool.duration_ms", round(elapsed * 1000))
            return {
                "stdout": "",
                "stderr": f"SyntaxError: {exc.msg} (line {exc.lineno})",
                "exit_code": 1,
                "duration_ms": round(elapsed * 1000),
            }

        try:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            elapsed = time.perf_counter() - start
            result = {
                "stdout": proc.stdout.strip(),
                "stderr": proc.stderr.strip(),
                "exit_code": proc.returncode,
                "duration_ms": round(elapsed * 1000),
            }
        except subprocess.TimeoutExpired:
            elapsed = time.perf_counter() - start
            result = {
                "stdout": "",
                "stderr": f"TimeoutError: code did not finish within {timeout}s",
                "exit_code": -1,
                "duration_ms": round(elapsed * 1000),
            }

        span.set_attribute("ai.tool.output", str(result))
        span.set_attribute("ai.tool.duration_ms", result["duration_ms"])
        return result


# ---------------------------------------------------------------------------
# Tool 2 — search_docs
# ---------------------------------------------------------------------------

# Tiny in-process knowledge-base so the demo works without network access.
_DOCS_KB: list[dict[str, str]] = [
    {
        "id": "typeerror-none",
        "title": "TypeError: 'NoneType' object is not subscriptable",
        "body": (
            "Raised when you try to index (e.g. obj[0]) a variable whose value "
            "is None.  Common causes: a function that forgets to return a value, "
            "or a dict.get() call that returns None when the key is missing.  "
            "Fix: add a None-check before indexing, or provide a default: "
            "obj = func() or []."
        ),
    },
    {
        "id": "keyerror-dict",
        "title": "KeyError: missing key in dictionary",
        "body": (
            "Raised when you access a dict with a key that doesn't exist.  "
            "Use dict.get(key, default) for safe access, or check 'if key in dict' "
            "before accessing.  For nested dicts consider dict.get('a', {}).get('b')."
        ),
    },
    {
        "id": "indexerror-list",
        "title": "IndexError: list index out of range",
        "body": (
            "Raised when you access a list at an index that is >= len(list).  "
            "Always guard with 'if index < len(lst)' or use try/except IndexError.  "
            "Common cause: off-by-one in loops or hardcoded index on variable-length data."
        ),
    },
    {
        "id": "recursionerror",
        "title": "RecursionError: maximum recursion depth exceeded",
        "body": (
            "Python's default recursion limit is 1000.  This fires when a function "
            "calls itself without a valid base case, or when the input is too deep.  "
            "Fix the base case, or for genuinely deep recursion use sys.setrecursionlimit "
            "or refactor to an iterative approach."
        ),
    },
    {
        "id": "attributeerror",
        "title": "AttributeError: object has no attribute",
        "body": (
            "Raised when you access an attribute or method that doesn't exist on an object.  "
            "Common causes: typo in attribute name, calling a method on the wrong type, "
            "or forgetting to initialise an attribute in __init__.  "
            "Use dir(obj) or help(obj) to inspect available attributes."
        ),
    },
    {
        "id": "valueerror-int",
        "title": "ValueError: invalid literal for int()",
        "body": (
            "Raised by int() when the string cannot be parsed as an integer.  "
            "Example: int('3.14') fails — use int(float('3.14')) instead.  "
            "Always validate or strip user input before conversion."
        ),
    },
]


def search_docs(query: str) -> dict[str, Any]:
    """
    Search the built-in error knowledge-base for entries relevant to *query*.
    Returns up to three matching articles ranked by keyword overlap.

    This tool deliberately uses a naive linear scan so the trace shows a
    realistic (if short) tool duration that grows with the KB size.
    """
    with _tool_span("search_docs", {"query": query}) as span:
        start = time.perf_counter()
        query_tokens = set(re.findall(r"\w+", query.lower()))

        scored: list[tuple[int, dict]] = []
        for entry in _DOCS_KB:
            text_tokens = set(re.findall(r"\w+", (entry["title"] + " " + entry["body"]).lower()))
            score = len(query_tokens & text_tokens)
            if score > 0:
                scored.append((score, entry))

        scored.sort(key=lambda t: t[0], reverse=True)
        results = [e for _, e in scored[:3]]

        elapsed = time.perf_counter() - start
        span.set_attribute("ai.tool.output", f"{len(results)} results")
        span.set_attribute("ai.tool.duration_ms", round(elapsed * 1000))
        return {
            "results": results,
            "count": len(results),
            "duration_ms": round(elapsed * 1000),
        }


# ---------------------------------------------------------------------------
# Tool 3 — analyze_error
# ---------------------------------------------------------------------------

def analyze_error(traceback_text: str) -> dict[str, Any]:
    """
    Parse a Python traceback string and return structured diagnostics:
    error_type, error_message, file, line_number, and a brief hint.

    Keeping parsing inside the agent (rather than the LLM) means we get a
    deterministic, cheap, low-latency span — a good example of tool vs LLM
    split that traces make visible.
    """
    with _tool_span("analyze_error", {"traceback_length": len(traceback_text)}) as span:
        start = time.perf_counter()

        lines = traceback_text.strip().splitlines()
        error_type = "Unknown"
        error_message = ""
        file_name = ""
        line_number = None

        # Last non-empty line is usually "ErrorType: message"
        for line in reversed(lines):
            line = line.strip()
            if line:
                match = re.match(r"^([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*Error[^\:]*|[A-Za-z][A-Za-z0-9_]*Exception[^\:]*):\s*(.*)", line)
                if match:
                    error_type = match.group(1)
                    error_message = match.group(2)
                break

        # Find the innermost "File ..., line N" reference
        for line in reversed(lines):
            m = re.search(r'File "([^"]+)", line (\d+)', line)
            if m:
                file_name = m.group(1)
                line_number = int(m.group(2))
                break

        # Simple hint map
        hints = {
            "TypeError": "Check that variable types match what the operation expects.",
            "KeyError": "Use dict.get(key, default) to avoid KeyError on missing keys.",
            "IndexError": "Guard list access with a bounds check: if i < len(lst).",
            "AttributeError": "Verify the object type and check for typos in the attribute name.",
            "ValueError": "Validate and sanitise input before type conversion.",
            "RecursionError": "Ensure your recursive function has a reachable base case.",
            "ZeroDivisionError": "Add a guard: if denominator != 0 before dividing.",
            "ImportError": "Check that the package is installed: pip install <package>.",
            "NameError": "Make sure the variable is defined before use in this scope.",
            "FileNotFoundError": "Verify the file path exists: use pathlib.Path.exists().",
        }
        hint = hints.get(error_type, "Review the traceback and check the documentation.")

        elapsed = time.perf_counter() - start
        result = {
            "error_type": error_type,
            "error_message": error_message,
            "file": file_name,
            "line_number": line_number,
            "hint": hint,
            "duration_ms": round(elapsed * 1000),
        }
        span.set_attribute("ai.tool.output", f"{error_type}: {error_message}")
        span.set_attribute("ai.tool.duration_ms", result["duration_ms"])
        return result


# ---------------------------------------------------------------------------
# Tool 4 — suggest_fix
# ---------------------------------------------------------------------------

_FIX_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (
        re.compile(r"(\w+)\[(\d+)\]"),
        "IndexError",
        textwrap.dedent("""\
            # Safe list access with bounds check
            index = {index}
            if index < len({var}):
                value = {var}[index]
            else:
                value = None  # or a sensible default
        """),
    ),
    (
        re.compile(r'(\w+)\["(\w+)"\]'),
        "KeyError",
        textwrap.dedent("""\
            # Safe dict access with .get()
            value = {var}.get("{key}", None)  # replace None with your default
        """),
    ),
]


def suggest_fix(code: str, error_type: str) -> dict[str, Any]:
    """
    Apply a heuristic patch to *code* based on *error_type*.
    Returns the patched code and a human-readable explanation.

    Intentionally simple — the goal is to show tool call latency in the
    trace, not to build a production linter.
    """
    with _tool_span("suggest_fix", {"error_type": error_type, "code_length": len(code)}) as span:
        start = time.perf_counter()
        fixed_code = code
        explanation = "No automatic fix available. Review the code manually."

        if "IndexError" in error_type:
            m = re.search(r"(\w+)\[(\d+)\]", code)
            if m:
                var, index = m.group(1), m.group(2)
                fixed_code = re.sub(
                    rf"{re.escape(var)}\[{re.escape(index)}\]",
                    f"{var}[{index}] if {index} < len({var}) else None",
                    code,
                    count=1,
                )
                explanation = (
                    f"Wrapped the index access on '{var}' with an inline bounds check.  "
                    f"If the index is out of range the expression evaluates to None instead "
                    f"of raising IndexError."
                )

        elif "KeyError" in error_type:
            m = re.search(r'(\w+)\["(\w+)"\]', code)
            if m:
                var, key = m.group(1), m.group(2)
                fixed_code = re.sub(
                    rf'{re.escape(var)}\["{re.escape(key)}"\]',
                    f'{var}.get("{key}")',
                    code,
                    count=1,
                )
                explanation = (
                    f"Replaced dict[key] with dict.get(key) on '{var}'.  "
                    f".get() returns None (or an optional default) instead of raising KeyError."
                )

        elif "TypeError" in error_type and "NoneType" in error_type:
            fixed_code = f"result = func_that_may_return_none()\nif result is not None:\n    # original code here\n    pass"
            explanation = "Added a None-check guard before using the result of a call that may return None."

        elif "ZeroDivisionError" in error_type:
            fixed_code = re.sub(r"/ (\w+)", r"/ \1 if \1 != 0 else 1", code, count=1)
            explanation = "Added an inline zero-guard on the denominator."

        elapsed = time.perf_counter() - start
        result = {
            "original_code": code,
            "fixed_code": fixed_code,
            "explanation": explanation,
            "changed": fixed_code != code,
            "duration_ms": round(elapsed * 1000),
        }
        span.set_attribute("ai.tool.output", explanation)
        span.set_attribute("ai.tool.duration_ms", result["duration_ms"])
        return result


# ---------------------------------------------------------------------------
# Registry — maps tool names (as OpenAI sees them) to Python callables
# ---------------------------------------------------------------------------

TOOL_REGISTRY: dict[str, Any] = {
    "run_code": run_code,
    "search_docs": search_docs,
    "analyze_error": analyze_error,
    "suggest_fix": suggest_fix,
}
