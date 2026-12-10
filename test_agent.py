"""
test_agent.py — Test suite for BugHunter.

Tests are split into:
  - Unit tests: tools in isolation (no OpenAI, no Sentry calls)
  - Integration tests: agent loop with mocked OpenAI (no real API calls)
  - Sentry span tests: verify spans are emitted for tool calls

Run with:
    python -m pytest test_agent.py -v
"""

from __future__ import annotations

import json
import textwrap
import unittest
from unittest.mock import MagicMock, patch

from tools import run_code, search_docs, analyze_error, suggest_fix


# ---------------------------------------------------------------------------
# 1. Tool unit tests
# ---------------------------------------------------------------------------

class TestRunCode(unittest.TestCase):
    def test_simple_success(self):
        result = run_code("print('hello')")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["stdout"], "hello")
        self.assertEqual(result["stderr"], "")
        self.assertIn("duration_ms", result)

    def test_syntax_error(self):
        result = run_code("def foo(:\n    pass")
        self.assertEqual(result["exit_code"], 1)
        self.assertIn("SyntaxError", result["stderr"])

    def test_runtime_error(self):
        result = run_code("x = []; print(x[5])")
        self.assertEqual(result["exit_code"], 1)
        self.assertIn("IndexError", result["stderr"])

    def test_timeout(self):
        result = run_code("while True: pass", timeout=1)
        self.assertEqual(result["exit_code"], -1)
        self.assertIn("TimeoutError", result["stderr"])

    def test_empty_code(self):
        result = run_code("")
        self.assertEqual(result["exit_code"], 0)

    def test_multiline_output(self):
        result = run_code("for i in range(3): print(i)")
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("0", result["stdout"])
        self.assertIn("2", result["stdout"])


class TestSearchDocs(unittest.TestCase):
    def test_finds_indexerror(self):
        result = search_docs("IndexError list out of range")
        self.assertGreater(result["count"], 0)
        titles = [r["title"] for r in result["results"]]
        self.assertTrue(any("IndexError" in t for t in titles))

    def test_finds_keyerror(self):
        result = search_docs("KeyError dictionary missing key")
        self.assertGreater(result["count"], 0)
        self.assertTrue(any("KeyError" in r["title"] for r in result["results"]))

    def test_no_match_returns_empty(self):
        result = search_docs("zzzzabcxyz99999")
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["results"], [])

    def test_max_three_results(self):
        result = search_docs("error exception Python")
        self.assertLessEqual(result["count"], 3)


class TestAnalyzeError(unittest.TestCase):
    _INDEX_TB = textwrap.dedent("""\
        Traceback (most recent call last):
          File "fruit.py", line 3, in <module>
            print(items[i])
        IndexError: list index out of range
    """)

    _KEY_TB = textwrap.dedent("""\
        Traceback (most recent call last):
          File "api.py", line 2, in <module>
            city = data["user"]["address"]["city"]
        KeyError: 'address'
    """)

    def test_parses_index_error(self):
        r = analyze_error(self._INDEX_TB)
        self.assertEqual(r["error_type"], "IndexError")
        self.assertIn("range", r["error_message"])
        self.assertEqual(r["file"], "fruit.py")
        self.assertEqual(r["line_number"], 3)

    def test_parses_key_error(self):
        r = analyze_error(self._KEY_TB)
        self.assertEqual(r["error_type"], "KeyError")
        self.assertEqual(r["file"], "api.py")
        self.assertEqual(r["line_number"], 2)

    def test_hint_is_present(self):
        r = analyze_error(self._INDEX_TB)
        self.assertTrue(len(r["hint"]) > 0)

    def test_unknown_error(self):
        r = analyze_error("Some random non-traceback text")
        self.assertIn("error_type", r)
        self.assertIn("hint", r)


class TestSuggestFix(unittest.TestCase):
    def test_index_error_fix(self):
        code = "items = [1, 2, 3]\nprint(items[5])"
        result = suggest_fix(code, "IndexError")
        self.assertTrue(result["changed"])
        self.assertIn("items", result["fixed_code"])
        self.assertNotEqual(result["fixed_code"], code)

    def test_key_error_fix(self):
        code = 'data = {}; x = data["key"]'
        result = suggest_fix(code, "KeyError")
        self.assertTrue(result["changed"])
        self.assertIn(".get(", result["fixed_code"])

    def test_zero_division_fix(self):
        code = "x = total / count"
        result = suggest_fix(code, "ZeroDivisionError")
        self.assertTrue(result["changed"])

    def test_no_fix_available(self):
        result = suggest_fix("pass", "SomeWeirdError")
        self.assertFalse(result["changed"])
        self.assertEqual(result["original_code"], result["fixed_code"])

    def test_original_code_preserved(self):
        code = "print(x[0])"
        result = suggest_fix(code, "IndexError")
        self.assertEqual(result["original_code"], code)


# ---------------------------------------------------------------------------
# 2. Sentry span emission tests
# ---------------------------------------------------------------------------

class TestSentrySpans(unittest.TestCase):
    """
    Verify that each tool emits an 'ai.tool.call' span.
    We mock sentry_sdk.start_span and check it's called with the right op.
    """

    def _make_span_ctx(self):
        """Return a mock context manager that tracks set_attribute calls."""
        span = MagicMock()
        span.__enter__ = MagicMock(return_value=span)
        span.__exit__ = MagicMock(return_value=False)
        return span

    @patch("tools.sentry_sdk.start_span")
    def test_run_code_emits_span(self, mock_start_span):
        mock_start_span.return_value = self._make_span_ctx()
        run_code("print(1)")
        mock_start_span.assert_called_once()
        call_kwargs = mock_start_span.call_args
        # SDK 3.x: op is passed via the 'sentry.op' attribute key
        attrs = call_kwargs.kwargs.get("attributes", {})
        self.assertEqual(attrs.get("sentry.op"), "ai.tool.call")

    @patch("tools.sentry_sdk.start_span")
    def test_search_docs_emits_span(self, mock_start_span):
        mock_start_span.return_value = self._make_span_ctx()
        search_docs("IndexError")
        mock_start_span.assert_called_once()

    @patch("tools.sentry_sdk.start_span")
    def test_analyze_error_emits_span(self, mock_start_span):
        mock_start_span.return_value = self._make_span_ctx()
        analyze_error("IndexError: test")
        mock_start_span.assert_called_once()

    @patch("tools.sentry_sdk.start_span")
    def test_suggest_fix_emits_span(self, mock_start_span):
        mock_start_span.return_value = self._make_span_ctx()
        suggest_fix("x = items[5]", "IndexError")
        mock_start_span.assert_called_once()


# ---------------------------------------------------------------------------
# 3. Integration test — agent loop (mocked OpenAI)
# ---------------------------------------------------------------------------

class TestAgentLoop(unittest.TestCase):
    """
    Test BugHunterAgent.run() with a fully mocked OpenAI client.
    Two-turn conversation: first response triggers a tool call,
    second response returns the final answer.
    """

    def _make_openai_response(self, content=None, tool_calls=None, finish_reason="stop"):
        """Build a fake openai ChatCompletion response."""
        choice = MagicMock()
        choice.finish_reason = finish_reason
        choice.message.content = content
        choice.message.tool_calls = tool_calls or []
        choice.message.model_dump = MagicMock(return_value={
            "role": "assistant",
            "content": content,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in (tool_calls or [])
            ],
        })

        response = MagicMock()
        response.choices = [choice]
        response.usage.total_tokens = 150
        return response

    def _make_tool_call(self, name: str, args: dict):
        tc = MagicMock()
        tc.id = f"call_{name}"
        tc.function.name = name
        tc.function.arguments = json.dumps(args)
        return tc

    @patch("agent.sentry_sdk.start_span")
    @patch("agent.OpenAI")
    def test_agent_runs_with_tool_call(self, MockOpenAI, mock_span):
        """Agent calls analyze_error tool then returns a final answer."""
        # SDK 3.x: start_span is used for both pipeline and child spans
        span = MagicMock()
        span.__enter__ = MagicMock(return_value=span)
        span.__exit__ = MagicMock(return_value=False)
        span.trace_id = "abc123"
        mock_span.return_value = span

        # First LLM call: triggers analyze_error tool
        tc = self._make_tool_call("analyze_error", {"traceback_text": "IndexError: list index out of range"})
        first_response = self._make_openai_response(tool_calls=[tc], finish_reason="tool_calls")

        # Second LLM call: final answer
        second_response = self._make_openai_response(
            content="The IndexError occurs because you're accessing index 5 on a 3-element list.",
            finish_reason="stop",
        )

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = [first_response, second_response]
        MockOpenAI.return_value = mock_client

        from agent import BugHunterAgent
        agent = BugHunterAgent(model="gpt-4o-mini")
        result = agent.run("I have an IndexError")

        self.assertIn("answer", result)
        self.assertEqual(result["iterations"], 2)
        self.assertGreater(result["total_tokens"], 0)
        self.assertIn("sentry_trace", result)
        # analyze_error should appear in tool call log
        tool_names = [tc["name"] for tc in result["tool_calls"]]
        self.assertIn("analyze_error", tool_names)

    @patch("agent.sentry_sdk.start_span")
    @patch("agent.OpenAI")
    def test_agent_handles_no_tool_calls(self, MockOpenAI, mock_span):
        """Agent returns a direct answer without tool calls."""
        span = MagicMock()
        span.__enter__ = MagicMock(return_value=span)
        span.__exit__ = MagicMock(return_value=False)
        span.trace_id = "def456"
        mock_span.return_value = span

        response = self._make_openai_response(
            content="Hello! Ask me about a Python error.",
            finish_reason="stop",
        )
        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = response
        MockOpenAI.return_value = mock_client

        from agent import BugHunterAgent
        agent = BugHunterAgent()
        result = agent.run("Hello")

        self.assertEqual(result["iterations"], 1)
        self.assertEqual(result["tool_calls"], [])


# ---------------------------------------------------------------------------
# 4. Flask API tests
# ---------------------------------------------------------------------------

class TestFlaskAPI(unittest.TestCase):
    def setUp(self):
        import os
        os.environ.setdefault("OPENAI_API_KEY", "sk-test")
        os.environ.setdefault("SENTRY_DSN", "")

        from app import app
        app.config["TESTING"] = True
        self.client = app.test_client()

    def test_health_endpoint(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn("status", data)
        self.assertEqual(data["status"], "ok")

    def test_scenarios_endpoint(self):
        resp = self.client.get("/api/scenarios")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIsInstance(data, list)
        self.assertGreater(len(data), 0)
        self.assertIn("id", data[0])
        self.assertIn("title", data[0])

    def test_debug_requires_message(self):
        resp = self.client.post("/api/debug", json={})
        self.assertEqual(resp.status_code, 400)

    def test_demo_unknown_id(self):
        resp = self.client.post("/api/demo/nonexistent_scenario")
        self.assertEqual(resp.status_code, 404)

    def test_index_returns_html(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"BugHunter", resp.data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
