"""The local model behind the brain (8 Dec 2026): Ollama on the server itself.

`client()` stands in for the Anthropic client the brain modules were written against (core/act.py, core/ask.py,
core/ai_brain.py, core/memory.py), exactly as core/gpt.py does for OpenAI: the same `messages.create(...)` call with
the same system blocks, messages, tools and output_config, carried to Ollama's /api/chat and handed back in the same
shape (content blocks text / tool_use, stop_reason, usage). Failures come back as the Anthropic SDK's own exception
classes, so every fallback the callers have keeps working.

One model does every job (OLLAMA_MODEL, the brain's own copy of Qwen3.5 4B on the VPS, "jarvis-brain"): whatever model
name a caller asks for is read as that one. Thinking is switched off on every call (the model answers at once; its
thinking on a CPU costs the seconds the reply should take, and Ollama issue 18916: a 4B returning only its thinking).
The model is reached on 127.0.0.1 only; nothing leaves the server.

Measured on the VPS (8 Dec 2026, 2 cores): about 43 prompt tokens read a second, 13–16 words written a second. So the
act brain sends this model its compact prompt (settings.JARVIS_AI_COMPACT, core/act.py), never the full one.
"""
import json
import logging
import re
import time

import anthropic
import httpx
from django.conf import settings

from .gpt import _Block, _Response  # noqa: SLF001 — the brain modules read exactly these shapes

log = logging.getLogger("jarvis.ollama")

LAST = {"at": None, "latency_ms": None, "model": "", "prompt_tokens": 0, "cached_tokens": 0, "output_tokens": 0,
        "load_ms": 0, "read_ms": 0, "write_ms": 0, "error": ""}
TOOL_OUTPUT_CHARS = 20000
TEMPERATURE = 0.2        # the brain's answers are facts and tool calls: steady, not creative


class OllamaError(Exception):
    def __init__(self, status: int, message: str, body=None, *, request: httpx.Request | None = None,
                 response: httpx.Response | None = None, timeout: bool = False):
        super().__init__(message)
        self.status, self.message, self.body = status, message, body
        self.request, self.response, self.timeout = request, response, timeout


def brain() -> bool:
    """The local model thinks (JARVIS_AI_PROVIDER=ollama)."""
    return getattr(settings, "JARVIS_AI_PROVIDER", "") == "ollama"


def model_name() -> str:
    return str(getattr(settings, "OLLAMA_MODEL", "") or "jarvis-brain")


def base_url() -> str:
    return str(getattr(settings, "OLLAMA_BASE_URL", "") or "http://127.0.0.1:11434").rstrip("/")


# Where the cache broke (10 Dec 2026: on his Mac most turns re-read everything after the system prompt and the tools,
# "cached 4538 of 7957"): each prompt's messages are kept by its first message and tool names, and when a call reads
# most of its prompt afresh the log says where it stopped being the last call's plus more — the message, its role,
# the character, the nearest tag before it. Never the words themselves.
_PREV: dict[int, list[str]] = {}


def _note_cache(body: dict, data: dict) -> None:
    msgs = [json.dumps(m, ensure_ascii=False, sort_keys=True, default=str) for m in body.get("messages") or []]
    if not msgs:
        return
    key = hash((msgs[0], tuple(str((t.get("function") or {}).get("name")) for t in body.get("tools") or [])))
    prev = _PREV.pop(key, None)
    _PREV[key] = msgs
    while len(_PREV) > 8:
        _PREV.pop(next(iter(_PREV)))
    prompt, cached = int(data.get("prompt_eval_count") or 0), int(data.get("prompt_eval_cached_count") or 0)
    if prev is None or prompt < 1500 or cached >= prompt * 0.9:
        return
    at = next((i for i, (a, b) in enumerate(zip(prev, msgs)) if a != b), None)
    if at is None:
        where = ("the window moved: fewer messages than the last call" if len(msgs) < len(prev)
                 else "nothing before the new turn changed (the model's own cache was lost: another prompt, a reload)")
    else:
        a, b = prev[at], msgs[at]
        char = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
        tags = re.findall(r"<([a-z_]+)", b[:char])
        role = str(json.loads(b).get("role") or "")
        where = f"message {at} of {len(msgs)} ({role}) changed at character {char} of {len(b)}, after <{tags[-1] if tags else '-'}>"
    log.info("ollama cache: %s of %s tokens from the cache; since the last call with this prompt, %s", cached, prompt, where)


def _remember(started: float, data: dict | None = None, error: str = "") -> None:
    data = data if isinstance(data, dict) else {}
    LAST.update(at=time.strftime("%Y-%m-%dT%H:%M:%S"), latency_ms=int((time.monotonic() - started) * 1000),
                model=str(data.get("model") or model_name()), prompt_tokens=int(data.get("prompt_eval_count") or 0),
                cached_tokens=int(data.get("prompt_eval_cached_count") or 0), output_tokens=int(data.get("eval_count") or 0),
                load_ms=int(data.get("load_duration") or 0) // 1_000_000, read_ms=int(data.get("prompt_eval_duration") or 0) // 1_000_000,
                write_ms=int(data.get("eval_duration") or 0) // 1_000_000, error=error[:200])


def _send(url: str, body: dict, timeout: float) -> httpx.Response:
    """The one HTTP call (tests replace it)."""
    return httpx.post(url, headers={"Content-Type": "application/json"},
                      content=json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"), timeout=timeout)


# The model out of reach (10 Dec 2026: the Mac slept, its tunnel into the VPS stayed half open, and every call waited
# out its whole timeout — the reader's 25 s, then the brain's 300 s — while the phone re-sent "Hi" every 20 s and the
# one gunicorn worker sat blocked). After a call that timed out or could not connect, calls fail at once for
# DOWN_SECONDS; the first call after that tries the model again.
DOWN_SECONDS = 30
_DOWN = {"until": 0.0}


def down() -> bool:
    return time.monotonic() < _DOWN["until"]


def _post(path: str, body: dict, timeout: float | None = None) -> dict:
    """POST to Ollama: the JSON answer, or OllamaError with the status, the message and the HTTP objects."""
    url = f"{base_url()}{path}"
    started = time.monotonic()
    if down():
        _remember(started, error="down")
        raise OllamaError(0, "The local model is out of reach (a call just failed); not tried again for a few seconds.",
                          request=httpx.Request("POST", url))
    try:
        resp = _send(url, body, timeout or settings.OLLAMA_TIMEOUT_SECONDS)
    except httpx.TimeoutException as err:
        _remember(started, error="timeout")
        _DOWN["until"] = time.monotonic() + DOWN_SECONDS
        log.warning("ollama: no answer in %.0f s from %s; calls fail at once for %d s", time.monotonic() - started, base_url(), DOWN_SECONDS)
        raise OllamaError(0, "The local model did not answer in time.", request=_request_of(err, url), timeout=True) from err
    except httpx.HTTPError as err:
        _remember(started, error=type(err).__name__)
        _DOWN["until"] = time.monotonic() + DOWN_SECONDS
        log.warning("ollama: %s could not be reached (%s); calls fail at once for %d s", base_url(), type(err).__name__, DOWN_SECONDS)
        raise OllamaError(0, f"The local model could not be reached ({type(err).__name__}).", request=_request_of(err, url)) from err
    _DOWN["until"] = 0.0
    try:
        data = resp.json()
    except ValueError:
        data = {"raw": resp.text[:500]}
    if not isinstance(data, dict):
        data = {"raw": data}
    if resp.status_code >= 400:
        message = str(data.get("error") or data.get("message") or f"Ollama returned HTTP {resp.status_code}.")
        _remember(started, error=message)
        raise OllamaError(resp.status_code, message, data, response=resp)
    _remember(started, data)
    return data


def _request_of(err: Exception, url: str) -> httpx.Request:
    try:
        return err.request  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return httpx.Request("POST", url)


def _get(block, key: str, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _text_of(content) -> str:
    """A tool_result's content (a string, or text blocks) as the one string a tool message carries."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(_get(b, "text") or "") for b in content if _get(b, "type") == "text")
    return json.dumps(content, ensure_ascii=False, default=str)


def _instructions(system) -> str:
    if not system:
        return ""
    if isinstance(system, str):
        return system
    return "\n\n".join(str(_get(b, "text") or "") for b in system if _get(b, "type", "text") == "text" and _get(b, "text"))


def _chat_messages(system, messages: list) -> list:
    """Anthropic messages (text, tool_use and tool_result blocks, as dicts or SDK objects) as Ollama chat messages:
    the system text first; an assistant turn's tool_use blocks as its tool_calls; every tool_result as a tool message
    named after the call it answers."""
    out: list = []
    instructions = _instructions(system)
    if instructions:
        out.append({"role": "system", "content": instructions})
    names: dict[str, str] = {}  # tool_use id -> tool name, so a result is given back under the right name
    for m in messages or []:
        role = str(_get(m, "role") or "user")
        content = _get(m, "content")
        if isinstance(content, str):
            if content.strip():
                out.append({"role": role, "content": content})
            continue
        texts: list[str] = []
        calls: list[dict] = []
        for block in content or []:
            kind = _get(block, "type")
            if kind == "text":
                text = str(_get(block, "text") or "")
                if text.strip():
                    texts.append(text)
            elif kind == "tool_use" and role == "assistant":
                call_id, name = str(_get(block, "id") or ""), str(_get(block, "name") or "")
                names[call_id] = name
                args = _get(block, "input") or {}
                calls.append({"id": call_id, "type": "function", "function": {"name": name, "arguments": args if isinstance(args, dict) else {}}})
            elif kind == "tool_result":
                if texts:
                    out.append({"role": role, "content": "\n".join(texts)})
                    texts = []
                call_id = str(_get(block, "tool_use_id") or "")
                out.append({"role": "tool", "tool_name": names.get(call_id, ""), "tool_call_id": call_id,
                            "content": _text_of(_get(block, "content"))[:TOOL_OUTPUT_CHARS]})
            # thinking and the like are another model's own: not carried
        if texts or calls:
            msg: dict = {"role": role, "content": "\n".join(texts)}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
    return out


def _tools(tools) -> list:
    """The brain's tools (Anthropic's input_schema, or OpenAI's function shape) as Ollama's; server-side tools (web
    search) have no local twin and are left out."""
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        if "input_schema" in t or str(t.get("type") or "") in ("function", "custom"):
            fn = t.get("function") if isinstance(t.get("function"), dict) else t
            out.append({"type": "function", "function": {
                "name": fn["name"], "description": fn.get("description") or "",
                "parameters": fn.get("input_schema") or fn.get("parameters") or {"type": "object", "properties": {}}}})
    return out


def _response(data: dict) -> _Response:
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    blocks, calls = [], 0
    text = str(message.get("content") or "")
    if text.strip():
        blocks.append(_Block(type="text", text=text, citations=None))
    for n, call in enumerate(message.get("tool_calls") or []):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                args = {}
        blocks.append(_Block(type="tool_use", id=str(call.get("id") or f"call_{n + 1}"), name=str(fn.get("name") or ""),
                             input=args if isinstance(args, dict) else {}))
        calls += 1
    reason = str(data.get("done_reason") or "")
    stop = "tool_use" if calls else "max_tokens" if reason == "length" else "end_turn"
    prompt_tokens, cached = int(data.get("prompt_eval_count") or 0), int(data.get("prompt_eval_cached_count") or 0)
    usage = _Block(input_tokens=max(0, prompt_tokens - cached), cache_read_input_tokens=cached, cache_creation_input_tokens=0,
                   output_tokens=int(data.get("eval_count") or 0), server_tool_use=_Block(web_search_requests=0))
    return _Response(blocks, stop, usage, str(data.get("model") or model_name()), "ollama")


_STATUS_ERRORS = {400: anthropic.BadRequestError, 401: anthropic.AuthenticationError, 403: anthropic.PermissionDeniedError,
                  404: anthropic.NotFoundError, 409: anthropic.ConflictError, 422: anthropic.UnprocessableEntityError,
                  429: anthropic.RateLimitError}


def _as_anthropic(err: OllamaError) -> anthropic.APIError:
    """The failure in the Anthropic SDK's classes, so the brain modules' fallbacks stay as they are."""
    if err.response is None:
        request = err.request or httpx.Request("POST", f"{base_url()}/api/chat")
        return anthropic.APITimeoutError(request=request) if err.timeout else anthropic.APIConnectionError(message=err.message, request=request)
    cls = _STATUS_ERRORS.get(err.status) or (anthropic.InternalServerError if err.status >= 500 else anthropic.APIStatusError)
    return cls(err.message, response=err.response, body=err.body)


class _Messages:
    def __init__(self, timeout: float):
        self._timeout = timeout

    def create(self, *, model: str, messages: list, max_tokens: int = 1024, system=None, tools=None, output_config: dict | None = None,  # noqa: ARG002 — one local model does every job
               tool_choice=None, **_ignored) -> _Response:
        """messages.create as the brain modules call it: the one local model, thinking off, the tools as functions."""
        body: dict = {"model": model_name(), "messages": _chat_messages(system, messages), "stream": False, "think": False,
                      "keep_alive": settings.OLLAMA_KEEP_ALIVE,
                      "options": {"num_ctx": int(settings.OLLAMA_NUM_CTX), "num_predict": int(max_tokens or 1024), "temperature": TEMPERATURE}}
        # Ollama has no tool_choice. "none" (answer now, no lookups) is NOT kept by dropping the tools: the tools are part
        # of the cached prefix, and a prompt without them is a new prompt the model reads from zero (8 Dec 2026, the first
        # real test: 86 s for the last round of a question). The tools stay; the caller's own note tells the model to
        # answer, and a call the model makes anyway is dropped below, its text kept.
        choice = str(_get(tool_choice, "type") or tool_choice or "auto") if tool_choice is not None else "auto"
        mapped = _tools(tools)
        if mapped:
            body["tools"] = mapped
        cfg = output_config if isinstance(output_config, dict) else {}
        fmt = cfg.get("format") if isinstance(cfg.get("format"), dict) else None
        if fmt and fmt.get("type") == "json_schema" and isinstance(fmt.get("schema"), dict) and not mapped:
            body["format"] = fmt["schema"]  # the answer constrained to the schema (never together with tools: a call is not that JSON)
        try:
            data = _post("/api/chat", body, self._timeout)
        except OllamaError as err:
            raise _as_anthropic(err) from err
        try:
            _note_cache(body, data)
        except Exception:  # noqa: BLE001 — a note for the log never costs the turn
            log.debug("ollama cache note failed", exc_info=True)
        response = _response(data)
        if choice == "none" and response.stop_reason == "tool_use":
            # Told to answer and it reached for a tool anyway: the call is dropped, what it wrote stands as the answer.
            response.content = [b for b in response.content if getattr(b, "type", "") != "tool_use"]
            response.stop_reason = "end_turn"
        return response


class _Client:
    def __init__(self, timeout: float):
        self.messages = _Messages(timeout)
        self.beta = _Beta(self.messages)


class _Beta:
    def __init__(self, messages: _Messages):
        self.messages = messages


def client(timeout: float | None = None) -> _Client:
    """A client the brain modules use exactly like anthropic.Anthropic(...) or gpt.client(...)."""
    return _Client(timeout or settings.OLLAMA_TIMEOUT_SECONDS)


# ------------------------------------------------------------------------- the Responses shape, for core/xai.py's callers
def responses(*, model: str, input, instructions: str | None = None, tools: list | None = None, tool_choice=None,  # noqa: A002, ARG001 — the shape core/xai.py takes
              json_schema: dict | None = None, schema_name: str = "result", reasoning_effort: str | None = None,
              max_output_tokens: int | None = None, timeout: float | None = None) -> dict:
    """One call in OpenAI's Responses shape (what core/compose.py and the checks send through core/xai.py), answered by
    the local model; the raw JSON comes back in that shape too (xai.output_text / xai.function_calls read it)."""
    messages: list = []
    if instructions:
        messages.append({"role": "system", "content": instructions})
    if isinstance(input, str):
        messages.append({"role": "user", "content": input})
    else:
        names: dict[str, str] = {}
        for item in input or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "")
            if kind == "function_call":
                try:
                    args = json.loads(item.get("arguments") or "{}")
                except ValueError:
                    args = {}
                names[str(item.get("call_id") or "")] = str(item.get("name") or "")
                messages.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": str(item.get("call_id") or ""), "type": "function", "function": {"name": str(item.get("name") or ""), "arguments": args}}]})
            elif kind == "function_call_output":
                call_id = str(item.get("call_id") or "")
                messages.append({"role": "tool", "tool_name": names.get(call_id, ""), "tool_call_id": call_id, "content": str(item.get("output") or "")[:TOOL_OUTPUT_CHARS]})
            elif item.get("role"):
                content = item.get("content")
                messages.append({"role": str(item["role"]), "content": content if isinstance(content, str) else _text_of(content)})
    body: dict = {"model": model_name(), "messages": messages, "stream": False, "think": False, "keep_alive": settings.OLLAMA_KEEP_ALIVE,
                  "options": {"num_ctx": int(settings.OLLAMA_NUM_CTX), "num_predict": int(max_output_tokens or 1024), "temperature": TEMPERATURE}}
    mapped = _tools(tools) if str(_get(tool_choice, "type") or tool_choice or "auto") != "none" else []
    if mapped:
        body["tools"] = mapped
    elif json_schema:
        body["format"] = json_schema
    data = _post("/api/chat", body, timeout)
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    output: list = []
    text = str(message.get("content") or "")
    if text.strip():
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text, "annotations": []}]})
    for n, call in enumerate(message.get("tool_calls") or []):
        fn = call.get("function") if isinstance(call, dict) and isinstance(call.get("function"), dict) else {}
        args = fn.get("arguments")
        output.append({"type": "function_call", "call_id": str(call.get("id") or f"call_{n + 1}"), "name": str(fn.get("name") or ""),
                       "arguments": args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)})
    return {"id": "ollama", "model": str(data.get("model") or model_name()), "status": "completed", "output": output,
            "usage": {"input_tokens": int(data.get("prompt_eval_count") or 0), "output_tokens": int(data.get("eval_count") or 0),
                      "input_tokens_details": {"cached_tokens": int(data.get("prompt_eval_cached_count") or 0)}}}


def warm(system_text: str, tools: list, timeout: float = 600) -> dict:
    """Read a prompt and its tools into the model's cache with one throwaway word of answer, so the first real turn on
    that prefix reads only its own words (the prefix of a turn is the system text and the tools, exactly as here).
    Returns what it cost: {"prompt_tokens", "cached_tokens", "read_ms", "total_ms"}; raises OllamaError when the
    model cannot be reached."""
    body: dict = {"model": model_name(), "messages": [{"role": "system", "content": system_text}, {"role": "user", "content": "ok"}],
                  "stream": False, "think": False, "keep_alive": settings.OLLAMA_KEEP_ALIVE,
                  "options": {"num_ctx": int(settings.OLLAMA_NUM_CTX), "num_predict": 1, "temperature": TEMPERATURE}}
    mapped = _tools(tools)
    if mapped:
        body["tools"] = mapped
    data = _post("/api/chat", body, timeout)
    return {"prompt_tokens": int(data.get("prompt_eval_count") or 0), "cached_tokens": int(data.get("prompt_eval_cached_count") or 0),
            "read_ms": int(data.get("prompt_eval_duration") or 0) // 1_000_000, "total_ms": int(data.get("total_duration") or 0) // 1_000_000}


def describe() -> str:
    """For /health: where the model is and what its last call cost in seconds."""
    if not brain():
        return "off"
    last = LAST
    if last.get("at"):
        return (f"on ({model_name()} at {base_url()}) · last call {last['latency_ms']} ms: read {last['prompt_tokens']} tokens "
                f"({last['cached_tokens']} cached) in {last['read_ms']} ms, wrote {last['output_tokens']} in {last['write_ms']} ms"
                + (f", load {last['load_ms']} ms" if last.get("load_ms") else "") + (f" · last error: {last['error']}" if last.get("error") else ""))
    return f"on ({model_name()} at {base_url()}) · no call yet"
