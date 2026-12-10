#!/usr/bin/env python3
"""
cli.py — Interactive command-line interface for BugHunter.

Usage:
    python cli.py                    # interactive REPL
    python cli.py --demo             # run all built-in demo scenarios
    python cli.py "my traceback"     # single question mode

The CLI is the fastest way to see Sentry traces appear live.
After each run, it prints the Sentry trace URL so you can jump straight
to the trace in the Sentry dashboard.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich import box
from dotenv import load_dotenv

load_dotenv()

from sentry_setup import sentry_init
from agent import BugHunterAgent

console = Console()

# ---------------------------------------------------------------------------
# Demo scenarios (used for --demo mode and the DEV.to write-up screenshots)
# ---------------------------------------------------------------------------

DEMO_SCENARIOS: list[dict] = [
    {
        "id": "scenario_1_indexerror",
        "title": "Scenario 1 — Classic IndexError",
        "message": textwrap.dedent("""\
            I have this code and it crashes. Can you debug it?

            ```python
            items = ["apple", "banana", "cherry"]
            for i in range(5):
                print(items[i])
            ```

            Traceback:
            Traceback (most recent call last):
              File "fruit.py", line 3, in <module>
                print(items[i])
            IndexError: list index out of range
        """),
    },
    {
        "id": "scenario_2_keyerror",
        "title": "Scenario 2 — KeyError in nested dict",
        "message": textwrap.dedent("""\
            Getting a KeyError when parsing API response:

            ```python
            response = {"user": {"name": "Alice"}}
            city = response["user"]["address"]["city"]
            print(city)
            ```

            Traceback:
            Traceback (most recent call last):
              File "api_parse.py", line 2, in <module>
                city = response["user"]["address"]["city"]
            KeyError: 'address'
        """),
    },
    {
        "id": "scenario_3_nonetype",
        "title": "Scenario 3 — NoneType is not subscriptable",
        "message": textwrap.dedent("""\
            My function returns None sometimes and downstream code crashes:

            ```python
            def find_user(users, name):
                for u in users:
                    if u["name"] == name:
                        return u
                # forgot: return None explicitly

            user = find_user([{"name": "Bob"}], "Alice")
            print(user["email"])
            ```

            Error: TypeError: 'NoneType' object is not subscriptable
        """),
    },
    {
        "id": "scenario_4_zerodivision",
        "title": "Scenario 4 — ZeroDivisionError",
        "message": textwrap.dedent("""\
            Simple stats calculation crashes on empty input:

            ```python
            def average(numbers):
                return sum(numbers) / len(numbers)

            print(average([]))
            ```

            ZeroDivisionError: division by zero
        """),
    },
]


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

def _print_header() -> None:
    console.print(
        Panel.fit(
            "[bold cyan]🔍 BugHunter[/bold cyan]\n"
            "[dim]AI-powered Python debugging · Traced with Sentry[/dim]",
            border_style="cyan",
        )
    )


def _print_result(result: dict) -> None:
    # Answer
    console.print("\n[bold green]✅ Answer[/bold green]")
    console.print(result["answer"])

    # Metrics table
    table = Table(box=box.SIMPLE, show_header=True, header_style="bold magenta")
    table.add_column("Metric", style="dim")
    table.add_column("Value", justify="right")
    table.add_row("LLM iterations", str(result["iterations"]))
    table.add_row("Total tokens used", str(result["total_tokens"]))
    table.add_row("Wall-clock time", f"{result['duration_ms']} ms")
    table.add_row("Sentry trace ID", result["sentry_trace"])

    console.print("\n[bold]📊 Run metrics[/bold]")
    console.print(table)

    # Tool call log
    if result["tool_calls"]:
        console.print("[bold]🔧 Tool calls[/bold]")
        for tc in result["tool_calls"]:
            if "error" in tc:
                console.print(f"  [red]✗ {tc['name']}[/red] — {tc['error']}")
            else:
                console.print(f"  [cyan]→ {tc['name']}[/cyan]  ({tc['duration_ms']} ms)")

    # Sentry link
    org = _sentry_org_slug()
    if org:
        url = f"https://sentry.io/organizations/{org}/performance/trace/{result['sentry_trace']}/"
        console.print(f"\n[dim]📡 View trace:[/dim] [link={url}]{url}[/link]")
    else:
        console.print(
            f"\n[dim]📡 Trace ID:[/dim] [yellow]{result['sentry_trace']}[/yellow]\n"
            "[dim]Set SENTRY_ORG_SLUG in .env to get a clickable URL.[/dim]"
        )
    console.print()


def _sentry_org_slug() -> str:
    return os.environ.get("SENTRY_ORG_SLUG", "")


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------

def run_demo(agent: BugHunterAgent) -> None:
    """Run all built-in scenarios in sequence."""
    console.print("\n[bold yellow]🚀 Demo mode — running all scenarios[/bold yellow]\n")
    for scenario in DEMO_SCENARIOS:
        console.rule(f"[bold]{scenario['title']}[/bold]")
        console.print(f"[dim]{scenario['message'][:200]}...[/dim]\n")

        try:
            result = agent.run(scenario["message"])
            _print_result(result)
        except Exception as exc:
            console.print(f"[red]Error: {exc}[/red]")


def run_interactive(agent: BugHunterAgent) -> None:
    """Interactive REPL."""
    _print_header()
    console.print(
        "[dim]Paste your Python error or describe the bug. "
        "Type [bold]exit[/bold] to quit, [bold]demo[/bold] to run scenarios.[/dim]\n"
    )

    while True:
        try:
            user_input = console.input("[bold cyan]You:[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Goodbye![/dim]")
            break

        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit", "q"}:
            console.print("[dim]Goodbye![/dim]")
            break
        if user_input.lower() == "demo":
            run_demo(agent)
            continue

        with console.status("[bold green]BugHunter is thinking...[/bold green]"):
            try:
                result = agent.run(user_input)
            except Exception as exc:
                console.print(f"[red]Agent error: {exc}[/red]")
                continue

        _print_result(result)


def run_single(agent: BugHunterAgent, message: str) -> None:
    """Single question mode (non-interactive)."""
    _print_header()
    console.print(f"[dim]Question:[/dim] {message[:200]}\n")
    with console.status("[bold green]BugHunter is thinking...[/bold green]"):
        result = agent.run(message)
    _print_result(result)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="BugHunter — AI Python debugger with Sentry tracing",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "question",
        nargs="?",
        help="Single question to ask the agent (non-interactive mode).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run all built-in demo scenarios in sequence.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="OpenAI model override (e.g. gpt-4o, gpt-4-turbo).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Output results as JSON (useful for scripting).",
    )
    args = parser.parse_args()

    sentry_init()
    agent = BugHunterAgent(model=args.model)

    if args.demo:
        if args.json_output:
            results = []
            for scenario in DEMO_SCENARIOS:
                result = agent.run(scenario["message"])
                result["scenario_id"] = scenario["id"]
                results.append(result)
            print(json.dumps(results, indent=2))
        else:
            run_demo(agent)
    elif args.question:
        result = agent.run(args.question)
        if args.json_output:
            print(json.dumps(result, indent=2))
        else:
            run_single(agent, args.question)
    else:
        run_interactive(agent)


if __name__ == "__main__":
    main()
