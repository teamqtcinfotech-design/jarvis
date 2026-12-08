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


def client(timeout: float):
    """A client with messages.create(...) in the Anthropic shape, from the provider that thinks."""
    if ollama.brain():
        return ollama.client(timeout)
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
