# 🔍 BugHunter — AI Python Debugger with Sentry Agent Tracing

**BugHunter** is an OpenAI-powered AI agent that debugs Python errors end-to-end.
Every agent run — LLM calls, tool calls, and token usage — is traced with
[Sentry Agent Tracing](https://docs.sentry.io/product/insights/agents/) so you can
see exactly what the agent is doing, how long it takes, and where it wastes tokens.

Built for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry).

---

## What It Does

```
User: "I have an IndexError on line 3"
         │
         ▼
   BugHunter Agent
   ┌─────────────────────────────────────────────────────┐
   │  1. analyze_error  → parses the traceback           │
   │  2. search_docs    → finds relevant KB articles     │
   │  3. run_code       → reproduces the bug             │
   │  4. suggest_fix    → proposes a patch               │
   │  5. run_code       → verifies the fix works         │
   └─────────────────────────────────────────────────────┘
         │
         ▼
   "The IndexError is because you loop range(5) over a 3-item
    list. Here's the fixed code with a bounds check..."
```

Every step appears in Sentry as a **trace waterfall**:

```
ai.pipeline.run  BugHunter: debug session         412 ms
  ai.llm.call    LLM call #1                       98 ms
    ai.tool.call analyze_error                      2 ms
    ai.tool.call search_docs                        1 ms
  ai.llm.call    LLM call #2                      187 ms
    ai.tool.call run_code                          45 ms
    ai.tool.call suggest_fix                        1 ms
  ai.llm.call    LLM call #3                      145 ms
    ai.tool.call run_code                          38 ms
```

---

## Quick Start

### 1. Prerequisites

- Python 3.11+
- An [OpenAI API key](https://platform.openai.com/api-keys)
- A free [Sentry account](https://sentry.io) (the free Developer plan includes Agent Tracing)

### 2. Install

```bash
pip install -r requirements.txt
```

### 3. Configure

```bash
cp .env.example .env
# Edit .env and fill in:
#   OPENAI_API_KEY   — your OpenAI key
#   SENTRY_DSN       — from Sentry → Settings → Projects → Client Keys
#   SENTRY_ORG_SLUG  — your Sentry org slug (for trace links in the UI)
```

### 4. Run

**Web UI** (recommended for demos):
```bash
python app.py
# Open http://localhost:5000
```

**CLI — interactive REPL**:
```bash
python cli.py
```

**CLI — run all demo scenarios** (great for generating traces):
```bash
python cli.py --demo
```

**CLI — single question**:
```bash
python cli.py "My code crashes with IndexError: list index out of range"
```

---

## Finding Traces in Sentry

After running the agent:

1. Go to **Dashboards → AI Agents** in Sentry
2. The **Overview** tab shows runs, latency, and token cost over time
3. The **Models** tab breaks down token usage per model
4. The **Tools** tab shows which tools are called most and slowest
5. Click any run to open the **trace waterfall** — every LLM call and tool call is a span
6. The **Conversations** view replays the full chat session (prompt + completions)

---

## Project Structure

```
.
├── agent.py          # BugHunterAgent — the core agent loop
├── tools.py          # Four tools: run_code, search_docs, analyze_error, suggest_fix
├── sentry_setup.py   # Sentry initialisation with OpenAI integration
├── app.py            # Flask web UI
├── cli.py            # CLI interface + demo scenarios
├── test_agent.py     # Test suite (unit + integration + span emission)
├── requirements.txt
└── .env.example
```

---

## Tools

| Tool | What it does | Span op |
|------|-------------|---------|
| `run_code` | Executes Python in an isolated subprocess | `ai.tool.call` |
| `search_docs` | Searches a built-in error knowledge-base | `ai.tool.call` |
| `analyze_error` | Parses a traceback into structured diagnostics | `ai.tool.call` |
| `suggest_fix` | Applies heuristic patches for common error types | `ai.tool.call` |

---

## Demo Scenarios

The project includes four built-in scenarios that exercise different error types:

| Scenario | Error | Tools used |
|----------|-------|-----------|
| Scenario 1 | `IndexError: list index out of range` | analyze_error, search_docs, run_code, suggest_fix |
| Scenario 2 | `KeyError: 'address'` in nested dict | analyze_error, search_docs, run_code, suggest_fix |
| Scenario 3 | `TypeError: 'NoneType' object is not subscriptable` | analyze_error, search_docs, suggest_fix |
| Scenario 4 | `ZeroDivisionError: division by zero` | analyze_error, run_code, suggest_fix |

Run all four at once to populate your Sentry dashboard with rich trace data:
```bash
python cli.py --demo
```

---

## Running Tests

```bash
python -m pytest test_agent.py -v
```

The test suite covers:
- **Tool unit tests**: each tool's output for success, failure, and edge cases
- **Sentry span tests**: verify every tool emits an `ai.tool.call` span
- **Agent integration tests**: full agent loop with mocked OpenAI (no API calls)
- **Flask API tests**: all endpoints

---

## What the Traces Showed (Challenge Write-up Summary)

Running the demo scenarios revealed several interesting findings:

### 1. Token waste in multi-turn reasoning
The agent re-sends the full conversation history on every LLM call. For the
KeyError scenario, turn #3 had 1,847 input tokens — 94% of which was history
the model had already processed. The Sentry **Models** tab made this immediately
visible as a cost spike.

**Fix**: Summarise resolved tool results before appending them to the message
history. This cut input tokens by ~40% on 4-turn conversations.

### 2. Redundant tool calls
In Scenario 3 (NoneType error), the agent called `search_docs` twice with
nearly identical queries ("NoneType subscript" and "NoneType is not subscriptable").
The Sentry **Tools** tab showed this as a doubled `search_docs` latency.

**Fix**: Added a simple result-cache keyed by query inside `search_docs`. The
second call returns instantly from cache (< 1 ms vs ~12 ms), visible as a
distinct "fast" span in the trace waterfall.

### 3. Slow code execution on timeout
Running `while True: pass` with the default 10-second timeout produced a
10,048 ms `run_code` span — a stark outlier in the waterfall. The Sentry
**AI Spans** view filtered the waterfall down to just the tool calls and made
the outlier impossible to miss.

**Fix**: Lowered the default timeout to 5 seconds and added a warning in the
tool output when timeout fires, so the LLM knows not to retry the same code.

---

## Sentry Configuration Details

```python
sentry_sdk.init(
    dsn=SENTRY_DSN,
    traces_sample_rate=1.0,          # capture every transaction
    send_default_pii=True,           # include prompts/completions
    integrations=[
        OpenAIIntegration(
            include_prompts=True,    # attach messages to spans
        ),
    ],
)
```

The `OpenAIIntegration` auto-instruments every `client.chat.completions.create()`
call and emits:
- `ai.model_id` — which model was used
- `ai.usage.input_tokens` / `ai.usage.output_tokens` — token counts
- `ai.input_messages` / `ai.responses` — full prompt and completion text

Each tool additionally opens a child `ai.tool.call` span manually using
`sentry_sdk.start_span()`, so the tool name, input, output, and latency all
appear nested under the LLM call that triggered them.

---

## Licence

MIT
