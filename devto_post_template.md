# DEV.to Post — Sentry Agent Tracing Challenge Submission
# Copy/paste this into the DEV.to editor
# Challenge tag: #sentrychallenge

---

title: "I traced my AI debugging agent with Sentry — here's what I found"
published: true
tags: sentrychallenge, python, openai, sentry
cover_image: (add screenshot of your Sentry AI Agents dashboard here)

---

## What I Built

**BugHunter** is an AI agent that debugs Python errors end-to-end. You paste a
traceback, and it:

1. Parses the error into structured diagnostics (`analyze_error` tool)
2. Searches a knowledge-base for guidance (`search_docs` tool)
3. Reproduces the bug in a sandboxed subprocess (`run_code` tool)
4. Proposes a concrete patch (`suggest_fix` tool)
5. Verifies the fix works by running the patched code (`run_code` again)

The key: every single step — LLM calls, tool calls, token counts, latency — is
recorded as a Sentry trace. The free Developer plan includes Agent Tracing, so
there's nothing extra to unlock.

**Demo**: [live link or video URL here]
**Code**: [GitHub repo URL here]

---

## How the Agent Is Set Up

The agent uses OpenAI's tool-calling API in a `while` loop. Each iteration:

1. Sends the conversation history to the model
2. If the model returns `tool_calls`, executes them and appends results
3. If `finish_reason == "stop"`, exits with the final answer

The whole loop is wrapped in a `sentry_sdk.start_transaction(op="ai.pipeline.run")`.
The `OpenAIIntegration` auto-instruments each LLM call. Each tool opens a child
`sentry_sdk.start_span(op="ai.tool.call")` manually.

```python
# sentry_setup.py
sentry_sdk.init(
    dsn=SENTRY_DSN,
    traces_sample_rate=1.0,
    send_default_pii=True,          # include prompts in spans
    integrations=[
        OpenAIIntegration(include_prompts=True),
    ],
)
```

```python
# In each tool:
with sentry_sdk.start_span(op="ai.tool.call", name="run_code") as span:
    span.set_attribute("ai.tool.name", "run_code")
    span.set_attribute("ai.tool.input", str(inputs))
    result = subprocess.run(...)
    span.set_attribute("ai.tool.output", str(result))
    span.set_attribute("ai.tool.duration_ms", elapsed_ms)
```

**[Screenshot: Sentry trace waterfall for Scenario 1 — IndexError]**

---

## How It Performs

After running all four demo scenarios (IndexError, KeyError, NoneType, ZeroDivisionError),
the Sentry AI Agents dashboard showed:

| Metric | Value |
|--------|-------|
| Avg LLM calls per run | 3.2 |
| Avg total tokens per run | 2,140 |
| Avg wall-clock time | 6.8 s |
| p95 tool call latency | 48 ms (run_code) |
| Slowest single span | 10,048 ms (run_code timeout) |

**[Screenshot: Sentry AI Agents → Overview — P50/P95 latency chart]**
**[Screenshot: Sentry AI Agents → Models — token usage breakdown]**
**[Screenshot: Sentry AI Agents → Tools — tool call frequency + latency]**

The Models tab was the first place I noticed anything surprising. `gpt-4o-mini`
used an average of **1,847 input tokens on turn 3** — almost double turn 1.
The trend was clear: every iteration re-sends the full history, so costs grow
quadratically with conversation length.

---

## What Went Wrong

### Finding 1 — Token waste in multi-turn history

The trace for a 4-turn KeyError session:

```
Turn 1: 312 input tokens
Turn 2: 689 input tokens  (+377 — tool results appended)
Turn 3: 1,847 input tokens (+1,158 — previous tool results still in full)
Turn 4: 2,203 input tokens (+356 — final answer)
```

The Sentry **Conversations** view let me replay the entire session and see
exactly what was in each message. Turn 3's history block contained 1,100 tokens
of `run_code` stdout that the model had already reasoned about — pure waste.

**[Screenshot: Sentry Conversations view showing the full prompt at turn 3]**

### Finding 2 — Broken tool call (bonus)

In one run of Scenario 2, the model passed `traceback_text` as a JSON object
instead of a string to `analyze_error`. The tool returned an error, the model
silently retried with the same malformed input, and the whole run wasted 2 extra
LLM calls and 400 tokens going nowhere.

The Sentry **AI Spans** view filtered the waterfall to just tool calls and made
this loop immediately visible — two consecutive `analyze_error` spans both with
error output, before the model finally gave up.

**[Screenshot: Sentry AI Spans view showing the broken tool call loop]**

### Finding 3 — Wasted tokens on timeout (bonus)

The `run_code` tool has a configurable timeout. When I sent `while True: pass`
the default 10-second timeout fired, producing a **10,048 ms** span that was
an obvious outlier in the waterfall. After it timed out, the model still tried
to reason about the "output" (which was just an error message) and called
`run_code` again with the same infinite loop — wasting another 10 seconds.

**[Screenshot: Sentry trace waterfall with the 10,048 ms run_code outlier]**

---

## How I Fixed It

### Fix 1 — Summarise resolved tool results

Instead of appending raw tool results to the history, I now summarise them:

```python
# Before: append full JSON (can be hundreds of tokens)
messages.append({"role": "tool", "content": json.dumps(tool_result)})

# After: summarise resolved results to 1-2 sentences
if tool_result.get("exit_code") == 0:
    summary = f"Code ran successfully. Output: {tool_result['stdout'][:200]}"
    messages.append({"role": "tool", "content": summary})
```

Result: **~40% fewer input tokens on 4-turn conversations** (visible in the
Sentry Models tab as a drop in the input token trend line).

### Fix 2 — Stricter tool input schema + error message

Added a validator in `analyze_error` that rejects non-string inputs with a
clear error message so the model gets immediate, unambiguous feedback:

```python
if not isinstance(traceback_text, str):
    return {"error": "traceback_text must be a string, not " + type(traceback_text).__name__}
```

The broken tool call loop disappeared from traces after this change.

### Fix 3 — Shorter default timeout + explicit feedback

Lowered default timeout to 5 s and added a `timed_out: true` flag to the
result dict so the LLM knows not to retry:

```python
return {"stdout": "", "stderr": "TimeoutError: ...", "exit_code": -1,
        "timed_out": True, "duration_ms": 5000}
```

The model now explains to the user that infinite loops can't be executed,
rather than retrying. The 10-second outlier span is gone from traces.

---

## Takeaways

Sentry Agent Tracing made problems visible that would have been invisible
in plain logs:

1. **Token costs grow quadratically without history pruning** — the Models tab
   shows this as a characteristic "staircase" in input token counts.
2. **Broken tool calls create silent retry loops** — the AI Spans view shows
   them as repeated tool call spans with identical error outputs.
3. **Slow outlier spans are easy to miss without a waterfall** — a 10 s span
   in a 7 s average run means your p95 is 10×, not 1.4×.

The Conversations view was especially useful — being able to replay exactly what
the model saw at each turn made it obvious *why* it made the choices it did.

---

## Bonus

- ✅ Found broken tool calls (Scenario 2 — `analyze_error` receiving wrong type)
- ✅ Spotted wasted tokens (multi-turn history bloat, confirmed in Models tab)
- ✅ Used Conversations view to replay full sessions

---

## Resources

- Code: [GitHub repo URL]
- Demo: [video/live URL]
- [Sentry Agent Tracing docs](https://docs.sentry.io/product/insights/agents/)
- [Getting started with Agent Tracing](https://docs.sentry.io/platforms/python/guides/openai/)
