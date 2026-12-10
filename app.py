"""
app.py — Flask web interface for BugHunter.

Endpoints:
  GET  /                  → Chat UI (single-page app)
  POST /api/debug         → Run agent, return JSON
  GET  /api/health        → Health check + Sentry status
  GET  /api/scenarios     → List built-in demo scenarios
  POST /api/demo/<id>     → Run a specific demo scenario

The UI is fully self-contained in this file (HTML/CSS/JS inlined) so there
are zero build steps — just `python app.py` and open http://localhost:5000.
"""

from __future__ import annotations

import os
import time
import traceback

from flask import Flask, jsonify, render_template_string, request
from dotenv import load_dotenv

load_dotenv()

from sentry_setup import sentry_init
from agent import BugHunterAgent
from cli import DEMO_SCENARIOS

sentry_init()

app = Flask(__name__)
_agent: BugHunterAgent | None = None


def get_agent() -> BugHunterAgent:
    global _agent
    if _agent is None:
        _agent = BugHunterAgent()
    return _agent


# ---------------------------------------------------------------------------
# HTML template (self-contained single-page UI)
# ---------------------------------------------------------------------------

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>BugHunter — AI Python Debugger with Sentry Tracing</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  :root {
    --bg: #0d1117; --surface: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #8b949e; --accent: #58a6ff;
    --green: #3fb950; --red: #f85149; --yellow: #d29922;
    --purple: #bc8cff; --font: -apple-system, "Segoe UI", system-ui, sans-serif;
  }
  body { background: var(--bg); color: var(--text); font-family: var(--font);
         font-size: 14px; line-height: 1.6; min-height: 100vh;
         display: flex; flex-direction: column; }
  header { background: var(--surface); border-bottom: 1px solid var(--border);
           padding: 12px 24px; display: flex; align-items: center; gap: 12px; }
  header h1 { font-size: 18px; color: var(--accent); }
  header span { color: var(--muted); font-size: 12px; }
  .sentry-badge { margin-left: auto; display: flex; align-items: center; gap: 6px;
                  font-size: 12px; color: var(--muted); }
  .sentry-badge .dot { width: 8px; height: 8px; border-radius: 50%;
                       background: var(--green); animation: pulse 2s infinite; }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.4} }

  .layout { display: flex; flex: 1; overflow: hidden; }

  /* Sidebar */
  aside { width: 280px; background: var(--surface); border-right: 1px solid var(--border);
          display: flex; flex-direction: column; overflow: hidden; }
  aside h2 { padding: 16px; font-size: 12px; text-transform: uppercase;
              letter-spacing: .08em; color: var(--muted); border-bottom: 1px solid var(--border); }
  .scenarios { overflow-y: auto; padding: 8px; }
  .scenario-btn { width: 100%; text-align: left; background: none; border: 1px solid transparent;
                  color: var(--text); padding: 10px 12px; border-radius: 6px; cursor: pointer;
                  font-size: 13px; transition: all .15s; }
  .scenario-btn:hover { background: rgba(88,166,255,.08); border-color: var(--border); }
  .scenario-btn .tag { font-size: 11px; color: var(--muted); display: block; margin-top: 2px; }

  /* Main chat */
  main { flex: 1; display: flex; flex-direction: column; overflow: hidden; }
  .messages { flex: 1; overflow-y: auto; padding: 24px; display: flex; flex-direction: column; gap: 16px; }

  .msg { max-width: 760px; }
  .msg.user { align-self: flex-end; }
  .msg.assistant { align-self: flex-start; width: 100%; max-width: 860px; }
  .bubble { padding: 12px 16px; border-radius: 10px; white-space: pre-wrap; word-break: break-word; }
  .user .bubble { background: var(--accent); color: #0d1117; }
  .assistant .bubble { background: var(--surface); border: 1px solid var(--border); }

  .metrics { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
  .metric-pill { background: rgba(255,255,255,.04); border: 1px solid var(--border);
                 border-radius: 20px; padding: 3px 10px; font-size: 12px; color: var(--muted); }
  .metric-pill .val { color: var(--text); font-weight: 600; }
  .tool-calls { margin-top: 10px; }
  .tool-calls h4 { font-size: 11px; color: var(--muted); text-transform: uppercase;
                   letter-spacing: .06em; margin-bottom: 6px; }
  .tool-chip { display: inline-flex; align-items: center; gap: 5px; background: rgba(188,140,255,.1);
               border: 1px solid rgba(188,140,255,.3); color: var(--purple); border-radius: 4px;
               padding: 2px 8px; font-size: 12px; margin: 2px; }
  .trace-link { display: inline-block; margin-top: 10px; font-size: 12px;
                color: var(--accent); text-decoration: none; }
  .trace-link:hover { text-decoration: underline; }

  .thinking { display: flex; align-items: center; gap: 8px; padding: 12px 16px;
              background: var(--surface); border: 1px solid var(--border);
              border-radius: 10px; color: var(--muted); font-size: 13px; }
  .thinking .dots span { animation: blink 1.4s infinite both; }
  .thinking .dots span:nth-child(2) { animation-delay: .2s; }
  .thinking .dots span:nth-child(3) { animation-delay: .4s; }
  @keyframes blink { 0%,80%,100%{opacity:0} 40%{opacity:1} }

  .input-row { border-top: 1px solid var(--border); padding: 16px 24px;
               display: flex; gap: 10px; align-items: flex-end; background: var(--bg); }
  textarea { flex: 1; background: var(--surface); border: 1px solid var(--border);
             color: var(--text); padding: 10px 14px; border-radius: 8px; font-family: var(--font);
             font-size: 14px; resize: none; outline: none; min-height: 44px; max-height: 180px;
             line-height: 1.5; }
  textarea:focus { border-color: var(--accent); }
  button.send { background: var(--accent); color: #0d1117; border: none; padding: 10px 20px;
                border-radius: 8px; font-size: 14px; font-weight: 600; cursor: pointer;
                white-space: nowrap; transition: opacity .15s; }
  button.send:hover { opacity: .85; }
  button.send:disabled { opacity: .4; cursor: not-allowed; }

  /* Scrollbar */
  ::-webkit-scrollbar { width: 6px; } ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
</style>
</head>
<body>
<header>
  <span style="font-size:22px">🔍</span>
  <h1>BugHunter</h1>
  <span>AI Python Debugger · Traced with Sentry</span>
  <div class="sentry-badge"><div class="dot"></div>Sentry tracing active</div>
</header>
<div class="layout">
  <aside>
    <h2>Demo Scenarios</h2>
    <div class="scenarios" id="scenarios"></div>
  </aside>
  <main>
    <div class="messages" id="messages">
      <div class="msg assistant">
        <div class="bubble">👋 Hi! I'm BugHunter.

Paste a Python error, traceback, or describe the bug you're seeing.
I'll analyze it, reproduce it, and suggest a fix — all while Sentry records every step as a trace.

Try one of the demo scenarios on the left to see it in action!</div>
      </div>
    </div>
    <div class="input-row">
      <textarea id="input" placeholder="Paste your Python traceback or describe the bug..." rows="1"></textarea>
      <button class="send" id="sendBtn" onclick="sendMessage()">Debug →</button>
    </div>
  </main>
</div>
<script>
const scenarios = {{ scenarios_json | safe }};

// Render sidebar
const sb = document.getElementById('scenarios');
scenarios.forEach(s => {
  const btn = document.createElement('button');
  btn.className = 'scenario-btn';
  btn.innerHTML = `${s.title}<span class="tag">click to run</span>`;
  btn.onclick = () => runScenario(s);
  sb.appendChild(btn);
});

function autoResize(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 180) + 'px';
}
document.getElementById('input').addEventListener('input', function(){ autoResize(this); });
document.getElementById('input').addEventListener('keydown', function(e){
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
});

function appendUserMsg(text) {
  const msgs = document.getElementById('messages');
  msgs.innerHTML += `<div class="msg user"><div class="bubble">${escHtml(text)}</div></div>`;
  scrollDown();
}

function appendThinking() {
  const msgs = document.getElementById('messages');
  const id = 'thinking-' + Date.now();
  msgs.innerHTML += `<div class="msg assistant" id="${id}"><div class="thinking">🤔 BugHunter is working<span class="dots"><span>.</span><span>.</span><span>.</span></span></div></div>`;
  scrollDown();
  return id;
}

function removeThinking(id) {
  const el = document.getElementById(id);
  if (el) el.remove();
}

function appendResult(result) {
  const msgs = document.getElementById('messages');
  const tools = (result.tool_calls || []).map(tc =>
    `<span class="tool-chip">🔧 ${escHtml(tc.name)} <span style="color:var(--muted)">${tc.duration_ms}ms</span></span>`
  ).join('');

  const traceHtml = result.sentry_trace
    ? `<a class="trace-link" href="https://sentry.io/organizations/{{ org_slug }}/performance/trace/${result.sentry_trace}/" target="_blank">
        📡 View trace in Sentry → ${result.sentry_trace.substring(0,16)}…
       </a>`
    : `<span style="font-size:12px;color:var(--muted)">📡 Trace ID: ${result.sentry_trace}</span>`;

  msgs.innerHTML += `
  <div class="msg assistant">
    <div class="bubble">${escHtml(result.answer)}</div>
    <div class="metrics">
      <div class="metric-pill">Iterations <span class="val">${result.iterations}</span></div>
      <div class="metric-pill">Tokens <span class="val">${result.total_tokens}</span></div>
      <div class="metric-pill">Time <span class="val">${result.duration_ms}ms</span></div>
    </div>
    ${tools ? `<div class="tool-calls"><h4>Tool calls</h4>${tools}</div>` : ''}
    ${traceHtml}
  </div>`;
  scrollDown();
}

function appendError(msg) {
  const msgs = document.getElementById('messages');
  msgs.innerHTML += `<div class="msg assistant"><div class="bubble" style="border-color:var(--red);color:var(--red)">❌ ${escHtml(msg)}</div></div>`;
  scrollDown();
}

function scrollDown() {
  const msgs = document.getElementById('messages');
  msgs.scrollTop = msgs.scrollHeight;
}

function escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

async function sendMessage() {
  const inp = document.getElementById('input');
  const text = inp.value.trim();
  if (!text) return;
  inp.value = '';
  autoResize(inp);

  appendUserMsg(text);
  const btn = document.getElementById('sendBtn');
  btn.disabled = true;
  const tid = appendThinking();

  try {
    const res = await fetch('/api/debug', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text})
    });
    removeThinking(tid);
    if (!res.ok) {
      const err = await res.json();
      appendError(err.error || 'Unknown error');
    } else {
      const data = await res.json();
      appendResult(data);
    }
  } catch(e) {
    removeThinking(tid);
    appendError('Network error: ' + e.message);
  } finally {
    btn.disabled = false;
    inp.focus();
  }
}

async function runScenario(scenario) {
  appendUserMsg(scenario.message);
  const btn = document.getElementById('sendBtn');
  btn.disabled = true;
  const tid = appendThinking();

  try {
    const res = await fetch('/api/demo/' + scenario.id, { method: 'POST' });
    removeThinking(tid);
    if (!res.ok) {
      const err = await res.json();
      appendError(err.error || 'Unknown error');
    } else {
      const data = await res.json();
      appendResult(data);
    }
  } catch(e) {
    removeThinking(tid);
    appendError('Network error: ' + e.message);
  } finally {
    btn.disabled = false;
  }
}
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    import json as _json
    scenarios_json = _json.dumps([
        {"id": s["id"], "title": s["title"], "message": s["message"]}
        for s in DEMO_SCENARIOS
    ])
    org_slug = os.environ.get("SENTRY_ORG_SLUG", "your-org")
    return render_template_string(
        HTML,
        scenarios_json=scenarios_json,
        org_slug=org_slug,
    )


@app.route("/api/debug", methods=["POST"])
def api_debug():
    data = request.get_json(force=True)
    message = (data or {}).get("message", "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 400

    try:
        result = get_agent().run(message)
        return jsonify(result)
    except Exception as exc:
        import sentry_sdk
        sentry_sdk.capture_exception(exc)
        return jsonify({"error": str(exc), "traceback": traceback.format_exc()}), 500


@app.route("/api/demo/<scenario_id>", methods=["POST"])
def api_demo(scenario_id: str):
    scenario = next((s for s in DEMO_SCENARIOS if s["id"] == scenario_id), None)
    if not scenario:
        return jsonify({"error": f"Unknown scenario: {scenario_id}"}), 404

    try:
        result = get_agent().run(scenario["message"])
        result["scenario_id"] = scenario_id
        return jsonify(result)
    except Exception as exc:
        import sentry_sdk
        sentry_sdk.capture_exception(exc)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/scenarios")
def api_scenarios():
    return jsonify([
        {"id": s["id"], "title": s["title"]}
        for s in DEMO_SCENARIOS
    ])


@app.route("/api/health")
def api_health():
    import sentry_sdk
    hub = sentry_sdk.get_client()
    return jsonify({
        "status": "ok",
        "sentry_configured": bool(os.environ.get("SENTRY_DSN")),
        "openai_configured": bool(os.environ.get("OPENAI_API_KEY")),
        "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        "environment": os.environ.get("SENTRY_ENVIRONMENT", "development"),
    })


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("FLASK_PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    print(f"BugHunter running at http://localhost:{port}")
    sentry_ok = bool(os.environ.get("SENTRY_DSN")) and "your-key" not in os.environ.get("SENTRY_DSN", "")
    openai_ok = bool(os.environ.get("OPENAI_API_KEY")) and "your-openai" not in os.environ.get("OPENAI_API_KEY", "")
    print(f"   Sentry DSN:  {'[OK] configured' if sentry_ok else '[!] not set - copy .env.example to .env and add your DSN'}")
    print(f"   OpenAI key:  {'[OK] configured' if openai_ok else '[!] not set - add your OPENAI_API_KEY to .env'}")
    app.run(host="0.0.0.0", port=port, debug=debug)
