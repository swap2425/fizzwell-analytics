"""Configuration, paths, environment loading, and brief questions."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from dotenv import dotenv_values, load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = REPO_ROOT / "fizzwell.db"
DOCS_DIR = REPO_ROOT / "docs"
THREADS_DB_PATH = REPO_ROOT / "data" / "threads.db"  # app-owned chat history; fizzwell.db stays read-only

DEFAULT_MODEL = "anthropic:claude-sonnet-5-5"
DEFAULT_REASONING_EFFORT = "medium"
DEFAULT_PORT = 8420
DEFAULT_RECURSION_LIMIT = 80  # ~39 tool calls; benchmark p95 was 18, max 27

BRIEF_QUESTIONS: list[str] = [
    "How many new customers did each market get in September 2026?",
    "What was UK CAC in September 2026?",
    "Which ad platform had the highest platform ROAS in the US in August 2026?",
    "UK subscription share went from 42% of orders in July 2026 to 67% in September. What's driving it?",
    "Why did US TikTok ROAS collapse in September 2026?",
    "How did US Meta spend change from August to September 2026?",
    "What was the 60-day repeat rate for customers acquired in July 2026, by market?",
    "Did the UK SUMMER20 promotion change average order value?",
    (
        'From the Head of Growth: "Our blended ROAS target is 3.0. Which market hit it '
        'in September, and how much UK budget should we move to the US?" '
        "Answer as you'd send it to them."
    ),
    "Which ad creative drove the most purchases in September 2026?",
]

_EMPTY_URL_VARS = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_API_URL",
    "OPENAI_BASE_URL",
    "AZURE_OPENAI_ENDPOINT",
)


def load_env() -> None:
    """Load .env from repo root and remove blank base-URL overrides."""
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        # A blank shell value would otherwise mask the .env value (override=False).
        for key in dotenv_values(env_file):
            if key in os.environ and not os.environ[key].strip():
                del os.environ[key]
        load_dotenv(env_file, override=False)

    for key in _EMPTY_URL_VARS:
        val = os.environ.get(key)
        if val is not None and not val.strip():
            os.environ.pop(key, None)

    # Ensure ChatAnthropic sees ANTHROPIC_API_URL if only ANTHROPIC_BASE_URL is set,
    # or vice versa, depending on which env var the installed langchain-anthropic reads.
    base_url = os.environ.get("ANTHROPIC_BASE_URL")
    if base_url and not os.environ.get("ANTHROPIC_API_URL"):
        os.environ["ANTHROPIC_API_URL"] = base_url


def get_model_name() -> str:
    """Return the configured provider:model string."""
    load_env()
    return os.environ.get("MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def get_reasoning_effort() -> str | None:
    """Return reasoning effort ('low'|'medium'|'high'), or None if disabled."""
    load_env()
    val = os.environ.get("REASONING_EFFORT", DEFAULT_REASONING_EFFORT).strip().lower()
    if val in ("", "none", "off", "false"):
        return None
    if val not in _EFFORTS:
        _warn_once(f"REASONING_EFFORT={val!r} is invalid (use low, medium or high); using {DEFAULT_REASONING_EFFORT}.")
        return DEFAULT_REASONING_EFFORT
    return val


_EFFORTS = ("low", "medium", "high")
_warned: set[str] = set()


def _warn_once(msg: str) -> None:
    if msg not in _warned:
        _warned.add(msg)
        print(msg, file=sys.stderr)
