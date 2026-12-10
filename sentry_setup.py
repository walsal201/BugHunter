"""
Sentry initialisation for BugHunter Agent.

Must be imported and sentry_init() called before any other SDK code runs.

Compatible with sentry-sdk >= 3.x (the OpenAIIntegration ships in the core
package — no [openai] extra needed).
"""

import os
import sentry_sdk
from sentry_sdk.integrations.openai import OpenAIIntegration  # ships in sentry-sdk core
from dotenv import load_dotenv

load_dotenv()


def sentry_init() -> None:
    """
    Initialise Sentry with Agent Tracing enabled.

    Key settings:
    - traces_sample_rate=1.0  → capture every transaction (good for demos)
    - send_default_pii=True   → include prompt/completion text in spans
    - OpenAIIntegration       → auto-instruments every openai.ChatCompletion call
    """
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    # Treat the placeholder value from .env.example as "not configured"
    if not dsn or "your-key" in dsn or "your-project-id" in dsn:
        print(
            "[sentry] WARNING: SENTRY_DSN not configured. "
            "Traces will not be sent. Copy .env.example to .env and fill in your DSN."
        )
        dsn = ""  # pass empty string so SDK skips transport setup cleanly

    sentry_sdk.init(
        dsn=dsn,
        # ------------------------------------------------------------------ #
        # Agent Tracing: capture 100 % of transactions so every agent run    #
        # shows up in Sentry's AI Agents dashboard.                           #
        # In production, lower this (e.g. 0.2) to control volume.            #
        # ------------------------------------------------------------------ #
        traces_sample_rate=1.0,
        # Note: send_default_pii was removed in sentry-sdk 3.x.              #
        # LLM prompt/completion text is included via OpenAIIntegration.       #
        environment=os.environ.get("SENTRY_ENVIRONMENT", "development"),
        release="bughunter-agent@1.0.0",
        integrations=[
            # OpenAIIntegration patches the OpenAI Python SDK to emit spans   #
            # for every chat.completions.create call with:                    #
            #   • ai.model_id                                                  #
            #   • ai.input_messages / ai.responses                            #
            #   • ai.usage.input_tokens / ai.usage.output_tokens              #
            OpenAIIntegration(),
        ],
    )
    print("[sentry] Initialised - environment=" + os.environ.get('SENTRY_ENVIRONMENT', 'development'))
