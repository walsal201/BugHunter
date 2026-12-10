"""
agent.py — BugHunter: an OpenAI tool-calling agent traced with Sentry.

Architecture
------------
  User message
       │
       ▼
  ┌─────────────────────────────────────────────────────────┐
  │  Sentry transaction  (op="ai.pipeline.run")             │
  │  ┌───────────────────────────────────────────────────┐  │
  │  │  while loop — agent reasons until STOP             │  │
  │  │  ┌─────────────────────────────────────────────┐  │  │
  │  │  │  LLM call  (auto-instrumented by OpenAI     │  │  │
  │  │  │            integration → "ai.chat" span)    │  │  │
  │  │  │  ┌─────────────────────────────────────────┐│  │  │
  │  │  │  │  Tool call span  (op="ai.tool.call")    ││  │  │
  │  │  │  └─────────────────────────────────────────┘│  │  │
  │  │  └─────────────────────────────────────────────┘  │  │
  │  └───────────────────────────────────────────────────┘  │
  └─────────────────────────────────────────────────────────┘
       │
       ▼
  Final answer + usage stats

Sentry captures:
  • Every LLM call with model, tokens, latency
  • Every tool call with name, input, output, latency
  • The full conversation (prompt + completions) in the Conversations view
  • Any exception — crash surfaces automatically as an error event
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import sentry_sdk
from openai import OpenAI
from dotenv import load_dotenv

from tools import TOOL_REGISTRY

load_dotenv()

# ---------------------------------------------------------------------------
# OpenAI tool schemas (what the model receives)
# ---------------------------------------------------------------------------

TOOLS_SCHEMA: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "run_code",
            "description": (
                "Execute a Python code snippet in an isolated subprocess. "
                "Returns stdout, stderr, exit_code, and duration_ms. "
                "Use this to reproduce the bug the user is describing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The Python code to execute.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Max seconds to allow the code to run. Default 10.",
                        "default": 10,
                    },
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_docs",
            "description": (
                "Search the error knowledge-base for articles related to the query. "
                "Use this when you need to look up guidance on a specific error type."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search terms, e.g. 'KeyError dictionary', 'NoneType subscript'.",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_error",
            "description": (
                "Parse a Python traceback string and return structured diagnostics: "
                "error_type, error_message, file, line_number, and a hint. "
                "Always call this first when the user provides a traceback."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "traceback_text": {
                        "type": "string",
                        "description": "The raw Python traceback text.",
                    }
                },
                "required": ["traceback_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_fix",
            "description": (
                "Apply a heuristic patch to the given code based on the error type. "
                "Returns original_code, fixed_code, and an explanation. "
                "Use after analyze_error to generate a concrete fix suggestion."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The Python code to patch.",
                    },
                    "error_type": {
                        "type": "string",
                        "description": "The error class name, e.g. 'IndexError', 'KeyError'.",
                    },
                },
                "required": ["code", "error_type"],
            },
        },
    },
]

SYSTEM_PROMPT = """You are BugHunter, an expert Python debugging assistant.

Your job is to help users understand, reproduce, and fix Python errors.

Workflow:
1. If the user provides a traceback, call analyze_error first to extract structured info.
2. Search the docs knowledge-base for relevant articles.
3. Reproduce the bug by calling run_code with minimal reproduction code.
4. Call suggest_fix to propose a concrete patch.
5. Verify the fix works by running the fixed code with run_code.
6. Present a clear, concise summary of: root cause, the fix applied, and how to avoid it in future.

Always be specific. Never guess — use tools to verify.
"""


# ---------------------------------------------------------------------------
# BugHunterAgent
# ---------------------------------------------------------------------------

class BugHunterAgent:
    """
    Tool-calling agent that wraps every run inside a Sentry transaction.
    """

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        self.client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        self.max_iterations = 10  # safety cap — prevents runaway loops

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(self, user_message: str) -> dict[str, Any]:
        """
        Run one full agent loop for *user_message*.

        Returns a dict with:
          - answer       : final natural-language answer
          - iterations   : number of LLM calls made
          - tool_calls   : list of {name, duration_ms} for each tool invoked
          - total_tokens : cumulative token usage across all LLM calls
          - duration_ms  : wall-clock time for the whole run
          - sentry_trace : the Sentry trace ID (for linking to the UI)
        """
        wall_start = time.perf_counter()

        # ------------------------------------------------------------------ #
        # Open a Sentry span for this agent run.                              #
        # sentry-sdk 3.x: start_span(name, attributes) — no start_transaction #
        # sentry.op="ai.pipeline.run" → shows in AI Agents dashboard.        #
        # ------------------------------------------------------------------ #
        with sentry_sdk.start_span(
            name="BugHunter: debug session",
            attributes={
                "sentry.op": "ai.pipeline.run",
                "agent.model": self.model,
                "user_message": user_message[:500],
            },
        ) as transaction:
            result = self._agent_loop(user_message, transaction)

            duration_ms = round((time.perf_counter() - wall_start) * 1000)
            result["duration_ms"] = duration_ms
            result["sentry_trace"] = transaction.trace_id

            transaction.set_attribute("total_tokens", result.get("total_tokens", 0))
            transaction.set_attribute("iterations", result.get("iterations", 0))

        return result

    # ------------------------------------------------------------------
    # Internal loop
    # ------------------------------------------------------------------

    def _agent_loop(self, user_message: str, transaction) -> dict[str, Any]:
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]

        total_tokens = 0
        iterations = 0
        tool_call_log: list[dict] = []

        for _ in range(self.max_iterations):
            iterations += 1

            # ---------------------------------------------------------------- #
            # LLM call — the OpenAI integration automatically creates an       #
            # "ai.chat" child span on this transaction with:                   #
            #   ai.model_id, ai.usage.input_tokens, ai.usage.output_tokens,   #
            #   ai.input_messages, ai.responses                                #
            # sentry-sdk 3.x: use start_span(name, attributes)                #
            # ---------------------------------------------------------------- #
            with sentry_sdk.start_span(
                name=f"LLM call #{iterations}",
                attributes={"sentry.op": "ai.llm.call"},
            ):
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    tools=TOOLS_SCHEMA,
                    tool_choice="auto",
                )

            # Accumulate token usage
            if response.usage:
                total_tokens += response.usage.total_tokens

            choice = response.choices[0]
            msg = choice.message

            # Add assistant message to history
            messages.append(msg.model_dump(exclude_unset=False))

            # ---- STOP -------------------------------------------------------
            if choice.finish_reason == "stop" or not msg.tool_calls:
                return {
                    "answer": msg.content or "(no response)",
                    "iterations": iterations,
                    "tool_calls": tool_call_log,
                    "total_tokens": total_tokens,
                }

            # ---- TOOL CALLS -------------------------------------------------
            for tc in msg.tool_calls:
                tool_name = tc.function.name
                try:
                    tool_args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_args = {}

                tool_fn = TOOL_REGISTRY.get(tool_name)
                if tool_fn is None:
                    tool_result = {"error": f"Unknown tool: {tool_name}"}
                    tool_call_log.append({"name": tool_name, "error": "unknown tool"})
                else:
                    # Each tool opens its own "ai.tool.call" span internally
                    tool_result = tool_fn(**tool_args)
                    tool_call_log.append({
                        "name": tool_name,
                        "duration_ms": tool_result.get("duration_ms", 0),
                    })

                # Feed result back to the conversation
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(tool_result),
                })

        # Reached max_iterations — return whatever we have
        return {
            "answer": "Reached maximum iteration limit without a final answer.",
            "iterations": iterations,
            "tool_calls": tool_call_log,
            "total_tokens": total_tokens,
        }
