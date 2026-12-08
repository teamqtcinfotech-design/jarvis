"""Which brain thinks (8 Dec 2026): one place for the choice the brain modules used to make each by themselves.

JARVIS_AI_PROVIDER picks it: "ollama" = the local model on the server (core/ollama.py), "openai" = GPT (core/gpt.py),
anything else = Claude through the Anthropic SDK. All three answer the same `messages.create(...)` call in the same
shape, so core/act.py, core/ask.py, core/ai_brain.py and core/memory.py do not know which one they talk to.
"""
import anthropic
from django.conf import settings

from . import gpt, ollama


def provider() -> str:
    return str(getattr(settings, "JARVIS_AI_PROVIDER", "") or "anthropic")


def local() -> bool:
    """The brain is the local model on the server (slow, one request at a time, one cached prompt: the act path alone
    should use it; the other readers stand aside)."""
    return ollama.brain()


def warm(system_text: str, tools: list) -> dict | None:
    """Read a prompt into the local model's cache ahead of its first real turn (core/act.py warm_local_brain); None on
    any other brain."""
    if not ollama.brain():
        return None
    return ollama.warm(system_text, tools)


def client(timeout: float):
    """A client with messages.create(...) in the Anthropic shape, from the provider that thinks."""
    if ollama.brain():
        # The local model is slow for every job (a command reader's 20 s would cut every turn): never less than its own timeout.
        return ollama.client(max(float(timeout or 0), float(settings.OLLAMA_TIMEOUT_SECONDS)))
    if gpt.brain():
        return gpt.client(timeout)
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=timeout, max_retries=1)


def describe() -> str:
    """For /health: the brain in one line."""
    if ollama.brain():
        return "local · " + ollama.describe()
    if gpt.brain():
        return f"openai · {settings.JARVIS_AI_ACT_MODEL}"
    return f"anthropic · {settings.JARVIS_AI_ACT_MODEL}"
