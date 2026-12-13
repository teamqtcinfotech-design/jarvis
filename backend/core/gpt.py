"""OpenAI's GPT for JARVIS (27 Nov 2026): the brain and the voice.

The brain: `client()` stands in for the Anthropic client the brain modules were written against (core/act.py,
core/ask.py, core/ai_brain.py, core/memory.py). They make the same `messages.create(...)` call with the same system
blocks, messages, tools and output_config; this module carries it to OpenAI's Responses API and hands the answer back
in the same shape (content blocks text / tool_use, stop_reason, usage), so the prompts, the tools and the day's
thread stay exactly as they are. Failures come back as the Anthropic SDK's own exception classes, so every fallback
the callers have keeps working.

The voice: a short-lived client secret for the phone's live line (core/livevoice.py), the realtime session in
OpenAI's shape, and the spoken lines (text in, PCM out) through the small realtime model, which OpenAI names as the
way forward for text-to-speech (its plain speech models retire on 6 January 2027).

Only this module talks to api.openai.com. The key never leaves the server.
"""
import base64
import contextvars
import json
import logging
import struct
import threading
import time

import anthropic
import httpx
from django.conf import settings

log = logging.getLogger("jarvis.gpt")

LAST = {"at": None, "latency_ms": None, "model": "", "cached_tokens": 0, "error": ""}
# The prompt cache key for the calls made in this context (3 Dec 2026): one per person for the act brain, so OpenAI
# routes every turn of a day's thread to the machine that already holds its prefix (the prompt, the tools, the
# memory, the thread so far). Set by the caller (core/act.py), "" = none.
CACHE_KEY: contextvars.ContextVar[str] = contextvars.ContextVar("gpt_cache_key", default="")

# How much room the model gets for its own thinking on top of the words asked for: OpenAI counts both against
# max_output_tokens, the brain modules ask for the words alone (Anthropic's max_tokens).
REASONING_ROOM = 6000
TOOL_OUTPUT_CHARS = 60000
# The brain's efforts (Anthropic's names) as OpenAI's; "none" and "minimal" are refused by the GPT-6.2 models (29 Nov 2026:
# a 400 on every turn sent the whole brain to the fixed engine), so both are "low".
EFFORTS = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "minimal": "low", "none": "low", "max": "xhigh"}
OPENAI_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
# JARVIS's male voices as Settings names them (the Grok names the phone knows) → the nearest OpenAI male voice.
VOICE_MAP = {"naksh": "cedar", "rex": "ash", "leo": "echo", "orion": "verse", "atlas": "ballad", "sirius": "cedar"}


class GptError(Exception):
    def __init__(self, status: int, message: str, body=None, *, request: httpx.Request | None = None,
                 response: httpx.Response | None = None, timeout: bool = False):
        super().__init__(message)
        self.status, self.message, self.body = status, message, body
        self.request, self.response, self.timeout = request, response, timeout


def configured() -> bool:
    return bool(settings.OPENAI_API_KEY)


def brain() -> bool:
    """GPT thinks (JARVIS_AI_PROVIDER)."""
    return settings.JARVIS_AI_PROVIDER == "openai"


def voice() -> bool:
    """GPT speaks and listens (JARVIS_VOICE_PROVIDER)."""
    return settings.JARVIS_VOICE_PROVIDER == "openai"


def _remember(started: float, model: str = "", usage: dict | None = None, error: str = "") -> None:
    LAST.update(at=time.strftime("%Y-%m-%dT%H:%M:%S"), latency_ms=int((time.monotonic() - started) * 1000), model=model,
                cached_tokens=int(((usage or {}).get("input_tokens_details") or {}).get("cached_tokens") or 0), error=error[:200])


def _send(url: str, body: dict, timeout: float) -> httpx.Response:
    """The one HTTP call (tests replace it)."""
    return httpx.post(url, headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}", "Content-Type": "application/json"},
                      content=json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"), timeout=timeout)


def _post(path: str, body: dict, timeout: float | None = None) -> dict:
    """POST to the API: the JSON answer, or GptError with the status, the message and the HTTP objects."""
    if not configured():
        raise GptError(0, "OPENAI_API_KEY is not set.")
    url = f"{settings.OPENAI_BASE_URL}{path}"
    started = time.monotonic()
    try:
        resp = _send(url, body, timeout or settings.JARVIS_AI_ANSWER_TIMEOUT_SECONDS)
    except httpx.TimeoutException as err:
        _remember(started, str(body.get("model") or ""), error="timeout")
        raise GptError(0, "OpenAI did not answer in time.", request=_request_of(err, url), timeout=True) from err
    except httpx.HTTPError as err:
        _remember(started, str(body.get("model") or ""), error=type(err).__name__)
        raise GptError(0, f"OpenAI could not be reached ({type(err).__name__}).", request=_request_of(err, url)) from err
    try:
        data = resp.json()
    except ValueError:
        data = {"raw": resp.text[:500]}
    if not isinstance(data, dict):
        data = {"raw": data}
    if resp.status_code >= 400:
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        message = str(err.get("message") or data.get("message") or f"OpenAI returned HTTP {resp.status_code}.")
        _remember(started, str(body.get("model") or ""), error=message)
        raise GptError(resp.status_code, message, data, response=resp)
    _remember(started, str(data.get("model") or body.get("model") or ""), usage=data.get("usage") if isinstance(data.get("usage"), dict) else None)
    return data


def _request_of(err: Exception, url: str) -> httpx.Request:
    try:
        return err.request  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return httpx.Request("POST", url)


# ------------------------------------------------------------------------------------------- the Responses API, raw
def responses(*, model: str, input, instructions: str | None = None, tools: list | None = None, tool_choice=None,
              json_schema: dict | None = None, schema_name: str = "result", reasoning_effort: str | None = None,
              max_output_tokens: int | None = None, timeout: float | None = None) -> dict:
    """One call to POST /responses in OpenAI's own shape (the shape core/xai.py's responses() takes). Returns the raw
    response JSON (xai.output_text / xai.function_calls read it)."""
    body: dict = {"model": model, "input": input, "store": False}
    if instructions:
        body["instructions"] = instructions
    if tools:
        body["tools"] = tools
    if tool_choice is not None:
        body["tool_choice"] = tool_choice
    if json_schema:
        body["text"] = {"format": {"type": "json_schema", "name": schema_name, "schema": json_schema, "strict": _strict_ok(json_schema)}}
    effort = EFFORTS.get(str(reasoning_effort or "").lower())
    if effort:
        body["reasoning"] = {"effort": effort}
    if max_output_tokens:
        body["max_output_tokens"] = int(max_output_tokens)
    return _post("/responses", body, timeout)


def model_for(xai_model: str) -> str:
    """The GPT model that does a job core/xai.py's callers name by a Grok model."""
    if not str(xai_model or "").startswith("grok"):
        return xai_model
    return settings.JARVIS_AI_ANSWER_MODEL if xai_model == settings.XAI_SMART_MODEL else settings.JARVIS_AI_COMMAND_MODEL


def _strict_ok(schema, depth: int = 0) -> bool:
    """Whether OpenAI's strict JSON mode takes this schema as it is: every object closed (additionalProperties false)
    with every property required, nothing it does not support. Otherwise the schema is sent unstrict."""
    if not isinstance(schema, dict) or depth > 10:
        return False
    if any(k in schema for k in ("allOf", "not", "if", "then", "else", "dependentRequired", "dependentSchemas", "oneOf")):
        return False
    if "anyOf" in schema:
        return all(_strict_ok(s, depth + 1) for s in schema["anyOf"])
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is not False or set(schema.get("required") or []) != set(props):
            return False
        return all(_strict_ok(p, depth + 1) for p in props.values())
    if kind == "array":
        items = schema.get("items")
        return _strict_ok(items, depth + 1) if isinstance(items, dict) else True
    return True


# ------------------------------------------------------------------------- the brain: an Anthropic-shaped client
class _Block:
    """One content block (text / tool_use) with the attributes the brain modules read and model_dump() for the thread."""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def model_dump(self, **_kwargs) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None and k != "citations"}

    def __repr__(self) -> str:
        return f"Block({self.__dict__!r})"


class _Response:
    def __init__(self, content: list, stop_reason: str, usage: _Block, model: str, id: str):  # noqa: A002 — the SDK's name
        self.content, self.stop_reason, self.usage, self.model, self.id = content, stop_reason, usage, model, id


def _get(block, key: str, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _text_of(content) -> str:
    """A tool_result's content (a string, or text blocks) as the one string a function_call_output carries."""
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


def _input_items(messages: list) -> list:
    """Anthropic messages (text, tool_use and tool_result blocks, as dicts or SDK objects) as Responses input items."""
    items: list = []
    for m in messages or []:
        role = str(_get(m, "role") or "user")
        content = _get(m, "content")
        texts: list[str] = []

        def flush():
            if texts:
                items.append({"role": role, "content": "\n".join(texts)})
                texts.clear()

        if isinstance(content, str):
            if content.strip():
                items.append({"role": role, "content": content})
            continue
        for block in content or []:
            kind = _get(block, "type")
            if kind == "text":
                text = str(_get(block, "text") or "")
                if text.strip():
                    texts.append(text)
            elif kind == "tool_use" and role == "assistant":
                flush()
                items.append({"type": "function_call", "call_id": str(_get(block, "id") or ""), "name": str(_get(block, "name") or ""),
                              "arguments": json.dumps(_get(block, "input") or {}, ensure_ascii=False, default=str)})
            elif kind == "tool_result":
                flush()
                items.append({"type": "function_call_output", "call_id": str(_get(block, "tool_use_id") or ""),
                              "output": _text_of(_get(block, "content"))[:TOOL_OUTPUT_CHARS]})
            # thinking, server_tool_use, web_search_tool_result and the like are the other model's own: not carried
        flush()
    return items


def _tool_choice(choice):
    """Anthropic's tool_choice ({"type": "auto" | "any" | "none"} or {"type": "tool", "name": ...}) as OpenAI's."""
    if choice is None:
        return None
    if isinstance(choice, str):
        return choice
    kind = str(_get(choice, "type") or "")
    if kind == "tool":
        return {"type": "function", "name": str(_get(choice, "name") or "")}
    return {"auto": "auto", "any": "required", "none": "none"}.get(kind)


def _tools(tools) -> list:
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        kind = str(t.get("type") or "")
        if "input_schema" in t or kind in ("function", "custom"):
            out.append({"type": "function", "name": t["name"], "description": t.get("description") or "",
                        "parameters": t.get("input_schema") or t.get("parameters") or {"type": "object", "properties": {}}, "strict": False})
        elif kind.startswith("web_search"):
            tool: dict = {"type": "web_search"}
            loc = t.get("user_location")
            if isinstance(loc, dict):
                tool["user_location"] = {k: v for k, v in loc.items() if k in ("type", "country", "city", "region", "timezone")}
            out.append(tool)
        # other server-side tools have no GPT twin: left out
    return out


def _response(data: dict) -> _Response:
    blocks, calls, refusal, searches = [], 0, False, 0
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("output_text", "text"):
                    cites = [_Block(type="url_citation", url=a.get("url"), title=a.get("title"))
                             for a in (part.get("annotations") or []) if isinstance(a, dict) and a.get("type") == "url_citation" and a.get("url")]
                    blocks.append(_Block(type="text", text=str(part.get("text") or ""), citations=cites or None))
                elif part.get("type") == "refusal":
                    refusal = True
        elif kind == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            blocks.append(_Block(type="tool_use", id=str(item.get("call_id") or item.get("id") or ""), name=str(item.get("name") or ""),
                                 input=args if isinstance(args, dict) else {}))
            calls += 1
        elif kind == "web_search_call":
            searches += 1
    details = data.get("incomplete_details") if isinstance(data.get("incomplete_details"), dict) else {}
    if refusal:
        stop = "refusal"
    elif calls:
        stop = "tool_use"
    elif data.get("status") == "incomplete" and details.get("reason") == "max_output_tokens":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    use = _Block(input_tokens=max(0, int(usage.get("input_tokens") or 0) - cached), cache_read_input_tokens=cached,
                 cache_creation_input_tokens=0, output_tokens=int(usage.get("output_tokens") or 0),
                 server_tool_use=_Block(web_search_requests=searches))
    return _Response(blocks, stop, use, str(data.get("model") or ""), str(data.get("id") or ""))


_STATUS_ERRORS = {400: anthropic.BadRequestError, 401: anthropic.AuthenticationError, 403: anthropic.PermissionDeniedError,
                  404: anthropic.NotFoundError, 409: anthropic.ConflictError, 422: anthropic.UnprocessableEntityError,
                  429: anthropic.RateLimitError}


def _as_anthropic(err: GptError) -> anthropic.APIError:
    """The failure in the Anthropic SDK's classes, so the brain modules' fallbacks stay as they are."""
    if err.response is None:
        request = err.request or httpx.Request("POST", f"{settings.OPENAI_BASE_URL}/responses")
        return anthropic.APITimeoutError(request=request) if err.timeout else anthropic.APIConnectionError(message=err.message, request=request)
    cls = _STATUS_ERRORS.get(err.status) or (anthropic.InternalServerError if err.status >= 500 else anthropic.APIStatusError)
    return cls(err.message, response=err.response, body=err.body)


class _Messages:
    def __init__(self, timeout: float):
        self._timeout = timeout

    def create(self, *, model: str, messages: list, max_tokens: int = 1024, system=None, tools=None, output_config: dict | None = None,
               tool_choice=None, **_ignored) -> _Response:
        """messages.create as the brain modules call it (betas / fallbacks of the beta client are taken and ignored)."""
        # The cached prefix (the prompt, the tools, the day's thread) is kept for a day, not the few minutes of the
        # default: a turn after a quiet half hour does not read the whole day again (28 Nov 2026; probed: accepted).
        body: dict = {"model": model, "input": _input_items(messages), "store": False, "prompt_cache_retention": "24h",
                      "max_output_tokens": int(max_tokens or 1024) + REASONING_ROOM}
        if getattr(settings, "OPENAI_SERVICE_TIER", ""):
            body["service_tier"] = settings.OPENAI_SERVICE_TIER  # "fast" (was "priority"): quicker, steadier processing at twice the price
        cache_key = CACHE_KEY.get()
        if cache_key:
            body["prompt_cache_key"] = cache_key[:64]
        instructions = _instructions(system)
        if instructions:
            body["instructions"] = instructions
        mapped = _tools(tools)
        if mapped:
            body["tools"] = mapped
            choice = _tool_choice(tool_choice)
            if choice is not None:
                body["tool_choice"] = choice
        cfg = output_config if isinstance(output_config, dict) else {}
        effort = EFFORTS.get(str(cfg.get("effort") or "").lower())
        if effort:
            body["reasoning"] = {"effort": effort}
        fmt = cfg.get("format") if isinstance(cfg.get("format"), dict) else None
        if fmt and fmt.get("type") == "json_schema" and isinstance(fmt.get("schema"), dict):
            body["text"] = {"format": {"type": "json_schema", "name": str(fmt.get("name") or "result"), "schema": fmt["schema"],
                                       "strict": _strict_ok(fmt["schema"])}}
        try:
            data = _post("/responses", body, self._timeout)
        except GptError as err:
            raise _as_anthropic(err) from err
        return _response(data)


class _Client:
    def __init__(self, timeout: float):
        self.messages = _Messages(timeout)
        self.beta = _Beta(self.messages)


class _Beta:
    def __init__(self, messages: _Messages):
        self.messages = messages


def client(timeout: float | None = None) -> _Client:
    """A client the brain modules use exactly like anthropic.Anthropic(...)."""
    return _Client(timeout or settings.JARVIS_AI_ANSWER_TIMEOUT_SECONDS)


# ------------------------------------------------------------------------------------------------------- the voice
def voice_name(name: str | None) -> str:
    """The OpenAI voice for a name from Settings (an OpenAI name as it is, a Grok name mapped, else the default)."""
    low = str(name or "").strip().lower()
    if low in OPENAI_VOICES:
        return low
    fallback = settings.OPENAI_TTS_VOICE if settings.OPENAI_TTS_VOICE in OPENAI_VOICES else "cedar"
    return VOICE_MAP.get(low, fallback)


def ws_url(model: str) -> str:
    return settings.OPENAI_BASE_URL.replace("https://", "wss://").replace("http://", "ws://") + f"/realtime?model={model}"


def client_secret(seconds: int = 300, model: str | None = None) -> dict:
    """A short-lived token the phone opens the live line with itself (the key stays here): {"value", "expires_at"}."""
    body = {"expires_after": {"anchor": "created_at", "seconds": max(10, min(int(seconds), 7200))},
            "session": {"type": "realtime", "model": model or settings.OPENAI_VOICE_MODEL}}
    return _post("/realtime/client_secrets", body)


def realtime_session(*, instructions: str, voice: str, tools: list, keyterms: list[str], rate: int, effort: str = "") -> dict:
    """The session the phone sends first (session.update), in OpenAI's shape: the persona, the form tools, the
    microphone and voice formats, server turn detection, and the transcription primed with the names it may hear."""
    transcription: dict = {"model": settings.OPENAI_TRANSCRIBE_MODEL}
    # The speaker's language, told rather than guessed (28 Nov 2026: Hindi guessed as Urdu came out in Arabic script).
    if getattr(settings, "OPENAI_TRANSCRIBE_LANGUAGE", ""):
        transcription["language"] = settings.OPENAI_TRANSCRIBE_LANGUAGE
    if keyterms:
        transcription["prompt"] = ("Hindi, Hinglish and English, in Devanagari or Latin letters, never Urdu or Arabic script. "
                                   "Names that may be said: " + ", ".join(keyterms[:40]))
    # The turn is taken when the speaker has finished a thought (semantic VAD), not at the first half-second pause of
    # Hinglish, and the phone's near-field noise reduction keeps room noise from starting turns (28 Nov 2026);
    # OPENAI_LIVE_VAD=server_vad goes back to the plain silence rule. create_response is OFF either way: the model
    # never answers by itself; the phone asks for a tool-only response when the speaker's turn is committed and a
    # speech-only response once the server's line is there (his go, 28 Nov 2026: no unasked speech, ever).
    vad = ({"type": "server_vad", "create_response": False, "interrupt_response": True} if settings.OPENAI_LIVE_VAD == "server_vad"
           else {"type": "semantic_vad", "eagerness": settings.OPENAI_LIVE_EAGERNESS, "create_response": False, "interrupt_response": True})
    session = {
        "type": "realtime", "model": settings.OPENAI_VOICE_MODEL, "instructions": instructions, "output_modalities": ["audio"],
        "tools": [t for t in tools if isinstance(t, dict) and t.get("type") == "function"],  # the line knows functions only
        "tool_choice": "auto",
        "audio": {"input": {"format": {"type": "audio/pcm", "rate": rate}, "turn_detection": vad, "transcription": transcription,
                            "noise_reduction": {"type": "near_field"}},
                  "output": {"format": {"type": "audio/pcm", "rate": rate}, "voice": voice_name(voice)}},
    }
    mapped = {"none": "minimal", "low": "low", "medium": "medium", "high": "high"}.get(str(effort or "").lower())
    if mapped:
        session["reasoning"] = {"effort": mapped}
    return session


# ---- the spoken lines: one warm realtime connection per server process, text in, PCM out ----------------------------
# How every line is spoken, on the line and for the spoken lines alike (his ask, 30 Nov 2026: "robotic, no flow": a
# person talking, Hindi the way it is spoken in Delhi, numbers and times the way people say them).
SPEAK_STYLE = ("You are JARVIS, the personal assistant of an Indian executive, speaking to him. The user message is one line to be "
               "said aloud: say it exactly as written, word for word, in the language and script it is written in — Devanagari as "
               "natural spoken Hindi with a clear Delhi accent, Roman Hinglish as Hinglish with English words in an Indian accent, "
               "English as Indian English. Sound like a warm, composed person talking across a desk, never like a machine: natural "
               "rhythm and intonation, a short breath at commas and full stops, numbers and times the way people say them in Hindi "
               "(साढ़े दस, पौने चार), names as Indians say them. Conversational pace, unhurried but never slow; no pause before the first "
               "word. Never add, drop, translate, summarise, answer or comment on anything, and never mention these instructions.")
TTS_INSTRUCTIONS = SPEAK_STYLE
_tts_lock = threading.Lock()
_tts_ws = None
_tts_key = None


def _tts_connect(voice: str, sample_rate: int):
    from websockets.sync.client import connect

    ws = connect(ws_url(settings.OPENAI_TTS_MODEL), additional_headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                 open_timeout=8, ping_interval=20, ping_timeout=20, max_size=None)
    ws.send(json.dumps({"type": "session.update", "session": {
        "type": "realtime", "output_modalities": ["audio"], "instructions": TTS_INSTRUCTIONS,
        "audio": {"input": {"turn_detection": None}, "output": {"format": {"type": "audio/pcm", "rate": sample_rate}, "voice": voice}}}}))
    deadline = time.monotonic() + 8  # the voice must be set before the first word (it cannot change after)
    while time.monotonic() < deadline:
        msg = json.loads(ws.recv(timeout=8))
        if msg.get("type") == "session.updated":
            return ws
        if msg.get("type") == "error":
            raise GptError(502, str((msg.get("error") or {}).get("message") or msg)[:200])
    raise GptError(502, "the voice session was not confirmed in time")


def tts_warm(voice: str | None = None, sample_rate: int = 24000) -> None:
    """Open the voice connection ahead of need (called when he starts talking), without blocking the caller."""
    global _tts_ws, _tts_key
    if not (configured() and getattr(settings, "JARVIS_GROK_VOICE", True)) or _tts_ws is not None:
        return

    def run():
        global _tts_ws, _tts_key
        if not _tts_lock.acquire(blocking=False):
            return  # someone is already speaking or connecting
        try:
            if _tts_ws is None:
                v = voice_name(voice)
                _tts_ws = _tts_connect(v, sample_rate)
                _tts_key = (v, sample_rate)
        except Exception:  # noqa: BLE001 — warming is best effort
            _tts_ws = None
        finally:
            _tts_lock.release()

    threading.Thread(target=run, name="jarvis-voice-warm", daemon=True).start()


# A line waits this long for the shared connection, then speaks on a connection of its own (11 Dec 2026: lines queued
# behind one stuck on a dead socket, with no limit, held every server thread and the VPS hung for 40 minutes).
TTS_WAIT_SECONDS = 2.5
TTS_RECV_SECONDS = 20  # no word from the voice for this long: the socket is dead


def _speak_on(ws, text: str, started: float, state: dict):
    """One line on one connection: PCM chunks as they come; state["first"] turns False with the first sound. Raises
    GptError when the voice refuses the line, anything else when the socket is broken."""
    ws.send(json.dumps({"type": "response.create", "response": {
        "conversation": "none", "output_modalities": ["audio"], "instructions": TTS_INSTRUCTIONS,
        "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text[:4000]}]}]}}))
    while True:
        msg = json.loads(ws.recv(timeout=TTS_RECV_SECONDS))
        kind = msg.get("type")
        if kind == "response.output_audio.delta":
            chunk = base64.b64decode(msg.get("delta") or "")
            if not chunk:
                continue
            if state["first"]:
                state["first"] = False
                LAST.update(at=time.strftime("%Y-%m-%dT%H:%M:%S"), latency_ms=int((time.monotonic() - started) * 1000),
                            model=settings.OPENAI_TTS_MODEL, error="")
            yield chunk
        elif kind == "response.done":
            response = msg.get("response") if isinstance(msg.get("response"), dict) else {}
            if state["first"] and response.get("status") in ("failed", "cancelled", "incomplete"):
                details = response.get("status_details") if isinstance(response.get("status_details"), dict) else {}
                raise GptError(502, f"voice response {response.get('status')}: {json.dumps(details, ensure_ascii=False)[:200]}")
            return
        elif kind == "error":
            raise GptError(502, str((msg.get("error") or {}).get("message") or msg)[:200])
        # response.created, output_item.added, the transcript deltas, rate_limits.updated: nothing to do


def _voice_failed(err) -> GptError:
    LAST.update(error=f"tts stream: {type(err).__name__}: {str(err)[:120]}")
    why = str(err)
    if "401" in why:
        why = "OpenAI refused the key (HTTP 401)"
    elif "429" in why:
        why = "OpenAI refused the voice (HTTP 429: rate limit or credits)"
    return GptError(502, f"voice stream failed: {why}")


def _tts_own(text: str, voice: str, sample_rate: int, started: float):
    """The shared connection is busy: this line on a connection of its own, closed after it (never queued)."""
    ws = None
    try:
        ws = _tts_connect(voice, sample_rate)
        yield from _speak_on(ws, text, started, {"first": True})
    except GptError:
        raise
    except GeneratorExit:
        raise
    except Exception as err:  # noqa: BLE001 — the caller falls back only when no sound came at all
        raise _voice_failed(err) from err
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass


def tts_stream(text: str, *, voice: str | None = None, sample_rate: int = 24000):
    """Yield raw 16-bit mono PCM chunks as the voice speaks the text (Hindi and English on the same connection).

    Each line is its own out-of-band response (nothing accumulates on the connection). The connection is kept open
    between sentences; a dead one is replaced once, silently. A line that finds the connection busy for more than
    TTS_WAIT_SECONDS speaks on its own connection instead of waiting. Raises GptError before the first chunk if the
    voice cannot be reached, so the caller can fall back.
    """
    global _tts_ws, _tts_key
    if not configured():
        raise GptError(0, "OPENAI_API_KEY is not set.")
    voice = voice_name(voice)
    key = (voice, sample_rate)
    started = time.monotonic()
    if not _tts_lock.acquire(timeout=TTS_WAIT_SECONDS):
        log.warning("voice: the shared connection is busy after %.1f s; this line gets its own", TTS_WAIT_SECONDS)
        yield from _tts_own(text, voice, sample_rate, started)
        return
    try:
        last_error = None
        for attempt in (1, 2):
            state = {"first": True}  # no sound yet: a connection that fails before the first chunk may be tried once more
            try:
                if _tts_ws is None or _tts_key != key:
                    if _tts_ws is not None:
                        try:
                            _tts_ws.close()
                        except Exception:  # noqa: BLE001
                            pass
                    _tts_ws = _tts_connect(voice, sample_rate)
                    _tts_key = key
                yield from _speak_on(_tts_ws, text, started, state)
                return
            except GptError:
                raise
            except GeneratorExit:
                # The phone stopped listening mid-sentence: this connection still has audio queued, so drop it.
                try:
                    _tts_ws.close()
                except Exception:  # noqa: BLE001
                    pass
                _tts_ws = None
                raise
            except Exception as err:  # noqa: BLE001 — stale or broken socket: reconnect once
                last_error = err
                try:
                    if _tts_ws is not None:
                        _tts_ws.close()
                except Exception:  # noqa: BLE001
                    pass
                _tts_ws = None
                if attempt == 2 or not state["first"]:
                    break
        raise _voice_failed(last_error)
    finally:
        _tts_lock.release()


def tts(text: str, *, voice: str | None = None, language: str = "hi", sample_rate: int = 24000, **_ignored) -> bytes:
    """Text in, a WAV file out (the whole line at once, for a caller that does not stream)."""
    pcm = b"".join(tts_stream(text, voice=voice, sample_rate=sample_rate))
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
    return header + b"data" + struct.pack("<I", len(pcm)) + pcm


def describe() -> str:
    if not configured():
        return "off (OPENAI_API_KEY not set)"
    return f"on (OpenAI {settings.OPENAI_TTS_MODEL} / {settings.OPENAI_VOICE_MODEL})" + (f" · last error: {LAST['error']}" if LAST.get("error") else "")
