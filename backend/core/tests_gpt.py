"""core/gpt.py (27 Nov 2026): OpenAI's GPT behind the brain's Anthropic-shaped calls, and the GPT voice behind xai's door."""
import json
from unittest import mock

import anthropic
import httpx
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from core import gpt, xai
from core.tests import BaseCase


def _reply(url: str, output: list, status: str = "completed", usage: dict | None = None, incomplete: dict | None = None) -> httpx.Response:
    body = {"id": "resp_1", "model": "gpt-6.2-sol", "status": status, "output": output,
            "usage": usage or {"input_tokens": 1200, "input_tokens_details": {"cached_tokens": 1000}, "output_tokens": 40}}
    if incomplete:
        body["incomplete_details"] = incomplete
    return httpx.Response(200, json=body, request=httpx.Request("POST", url))


def _text(text: str, annotations: list | None = None) -> dict:
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text, "annotations": annotations or []}]}


@override_settings(OPENAI_API_KEY="sk-test", JARVIS_AI_PROVIDER="openai", JARVIS_AI_ENABLED=True, OPENAI_BASE_URL="https://api.openai.com/v1")
class GptBrainTests(SimpleTestCase):
    def test_the_cache_key_of_the_context_and_the_service_tier_ride_on_the_call(self):
        # 3 Dec 2026: one prompt cache key per person for the act brain (every turn of the day to the cached prefix),
        # and OpenAI's Fast mode when the server asks for it; neither when not.
        bodies: list[dict] = []

        def send(url, body, timeout):
            bodies.append(body)
            return _reply(url, [_text("ji")])

        with mock.patch("core.gpt._send", side_effect=send):
            gpt.client(5).messages.create(model="gpt-6.2-sol", messages=[{"role": "user", "content": "hi"}])
            token = gpt.CACHE_KEY.set("jarvis-act-7")
            try:
                with override_settings(OPENAI_SERVICE_TIER="fast"):
                    gpt.client(5).messages.create(model="gpt-6.2-sol", messages=[{"role": "user", "content": "hi"}])
            finally:
                gpt.CACHE_KEY.reset(token)
            gpt.client(5).messages.create(model="gpt-6.2-sol", messages=[{"role": "user", "content": "hi"}])
        self.assertNotIn("prompt_cache_key", bodies[0])
        self.assertNotIn("service_tier", bodies[0])
        self.assertEqual((bodies[1]["prompt_cache_key"], bodies[1]["service_tier"], bodies[1]["prompt_cache_retention"]), ("jarvis-act-7", "fast", "24h"))
        self.assertNotIn("prompt_cache_key", bodies[2])  # the context was reset: the next call carries none

    def test_the_brain_call_is_carried_in_openais_shape_and_comes_back_in_anthropics(self):
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(url=url, body=body, timeout=timeout)
            return _reply(url, [
                {"type": "reasoning", "summary": []},
                {"type": "function_call", "call_id": "call_9", "name": "find_items", "arguments": json.dumps({"words": "Sharma"})},
                _text("looking", [{"type": "url_citation", "url": "https://x.in/a", "title": "A", "start_index": 0, "end_index": 3}]),
            ])

        with mock.patch("core.gpt._send", side_effect=send):
            r = gpt.client(12).messages.create(
                model="gpt-6.2-sol", max_tokens=500,
                system=[{"type": "text", "text": "You are JARVIS.", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "Known: likes tea."}],
                messages=[
                    {"role": "user", "content": "Sharma wali meeting 7 baje kar do"},
                    {"role": "assistant", "content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "toolu_1", "name": "find_items", "input": {"words": "Sharma"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": '[{"id": 1}]', "cache_control": {"type": "ephemeral"}}]},
                ],
                tools=[{"name": "find_items", "description": "find", "input_schema": {"type": "object", "properties": {"words": {"type": "string"}}}},
                       {"type": "web_search_20260209", "name": "web_search", "max_uses": 3,
                        "user_location": {"type": "approximate", "country": "IN", "timezone": "Asia/Kolkata"}}],
                output_config={"effort": "medium"})
        body = sent["body"]
        self.assertEqual((sent["url"], sent["timeout"]), ("https://api.openai.com/v1/responses", 12))
        self.assertEqual(body["model"], "gpt-6.2-sol")
        self.assertEqual(body["instructions"], "You are JARVIS.\n\nKnown: likes tea.")
        self.assertEqual(body["reasoning"], {"effort": "medium"})
        self.assertEqual(body["max_output_tokens"], 500 + gpt.REASONING_ROOM)
        self.assertFalse(body["store"])
        self.assertEqual(body["input"], [
            {"role": "user", "content": "Sharma wali meeting 7 baje kar do"},
            {"role": "assistant", "content": "ok"},
            {"type": "function_call", "call_id": "toolu_1", "name": "find_items", "arguments": '{"words": "Sharma"}'},
            {"type": "function_call_output", "call_id": "toolu_1", "output": '[{"id": 1}]'},
        ])
        self.assertEqual(body["tools"], [
            {"type": "function", "name": "find_items", "description": "find", "parameters": {"type": "object", "properties": {"words": {"type": "string"}}}, "strict": False},
            {"type": "web_search", "user_location": {"type": "approximate", "country": "IN", "timezone": "Asia/Kolkata"}},
        ])
        self.assertNotIn("cache_control", json.dumps(body))
        # The answer, exactly as the brain modules read it.
        self.assertEqual(r.stop_reason, "tool_use")
        self.assertEqual([b.type for b in r.content], ["tool_use", "text"])
        call, text = r.content
        self.assertEqual((call.id, call.name, call.input), ("call_9", "find_items", {"words": "Sharma"}))
        self.assertEqual(call.model_dump(mode="json", exclude_none=True), {"type": "tool_use", "id": "call_9", "name": "find_items", "input": {"words": "Sharma"}})
        self.assertEqual((text.text, text.citations[0].url, text.citations[0].title), ("looking", "https://x.in/a", "A"))
        self.assertEqual(text.model_dump(), {"type": "text", "text": "looking"})  # the thread keeps the words, not the citations
        self.assertEqual((r.usage.input_tokens, r.usage.cache_read_input_tokens, r.usage.output_tokens), (200, 1000, 40))
        self.assertEqual(r.usage.server_tool_use.web_search_requests, 0)

    def test_tool_choice_travels_in_openais_shape(self):
        # core/act.py's last round ("answer now") offers the tools with none allowed; the mapping is Anthropic's names to OpenAI's.
        seen = []

        def send(url, body, timeout):
            seen.append(body.get("tool_choice"))
            return _reply(url, [_text("{}")])

        tools = [{"name": "diary", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
        with mock.patch("core.gpt._send", side_effect=send):
            c = gpt.client()
            c.messages.create(model="m", messages=[{"role": "user", "content": "q"}], tools=tools)
            c.messages.create(model="m", messages=[{"role": "user", "content": "q"}], tools=tools, tool_choice={"type": "none"})
            c.messages.create(model="m", messages=[{"role": "user", "content": "q"}], tools=tools, tool_choice={"type": "any"})
            c.messages.create(model="m", messages=[{"role": "user", "content": "q"}], tools=tools, tool_choice={"type": "tool", "name": "diary"})
            c.messages.create(model="m", messages=[{"role": "user", "content": "q"}], tool_choice={"type": "none"})  # no tools: nothing to choose
        self.assertEqual(seen, [None, "none", "required", {"type": "function", "name": "diary"}, None])

    def test_the_answer_blocks_can_be_sent_back_as_the_next_turns_history(self):
        # core/ask.py appends response.content (the blocks themselves) to its messages: they must travel too.
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: _reply(url, [
                {"type": "function_call", "call_id": "call_1", "name": "look", "arguments": "{}"}])):
            first = gpt.client().messages.create(model="m", messages=[{"role": "user", "content": "q"}])
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(body=body)
            return _reply(url, [_text("done")])

        with mock.patch("core.gpt._send", side_effect=send):
            gpt.client().messages.create(model="m", messages=[
                {"role": "user", "content": "q"}, {"role": "assistant", "content": first.content},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": [{"type": "text", "text": "fact"}]}]}])
        self.assertEqual(sent["body"]["input"][1:], [{"type": "function_call", "call_id": "call_1", "name": "look", "arguments": "{}"},
                                                     {"type": "function_call_output", "call_id": "call_1", "output": "fact"}])

    def test_a_json_schema_answer_is_asked_for_strictly_when_the_schema_allows(self):
        schema = {"type": "object", "properties": {"intent": {"type": "string", "enum": ["a", "b"]}, "n": {"type": "integer"},
                                                   "more": {"type": "array", "items": {"type": "object", "properties": {"t": {"type": "string"}},
                                                                                       "required": ["t"], "additionalProperties": False}}},
                  "required": ["intent", "n", "more"], "additionalProperties": False}
        loose = {"type": "object", "properties": {"section": {"type": "string"}}}  # not closed, nothing required: sent unstrict
        sent: list = []

        def send(url, body, timeout):
            sent.append(body)
            return _reply(url, [_text('{"intent": "a", "n": 2, "more": []}')])

        with mock.patch("core.gpt._send", side_effect=send):
            r = gpt.client().messages.create(model="m", max_tokens=100, system="S", messages=[{"role": "user", "content": "x"}],
                                             output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}})
            gpt.client().beta.messages.create(model="m", max_tokens=100, system="S", messages=[{"role": "user", "content": "x"}],
                                              betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                                              output_config={"effort": "none", "format": {"type": "json_schema", "schema": loose}})
        self.assertEqual(sent[0]["text"], {"format": {"type": "json_schema", "name": "result", "schema": schema, "strict": True}})
        self.assertEqual(sent[0]["reasoning"], {"effort": "low"})
        self.assertFalse(sent[1]["text"]["format"]["strict"])
        self.assertEqual(sent[1]["reasoning"], {"effort": "low"})  # "none" is refused by the GPT-6.2 models
        self.assertNotIn("betas", sent[1])
        self.assertEqual((r.stop_reason, json.loads(r.content[0].text)), ("end_turn", {"intent": "a", "n": 2, "more": []}))

    def test_stop_reasons_refusal_cut_off_and_a_web_search_counted(self):
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: _reply(url, [
                {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}])):
            self.assertEqual(gpt.client().messages.create(model="m", messages=[{"role": "user", "content": "x"}]).stop_reason, "refusal")
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: _reply(url, [_text("half")], status="incomplete",
                                                                                     incomplete={"reason": "max_output_tokens"})):
            self.assertEqual(gpt.client().messages.create(model="m", messages=[{"role": "user", "content": "x"}]).stop_reason, "max_tokens")
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: _reply(url, [{"type": "web_search_call", "status": "completed"}, _text("32 degrees")])):
            r = gpt.client().messages.create(model="m", messages=[{"role": "user", "content": "x"}])
        self.assertEqual((r.stop_reason, r.content[0].text, r.usage.server_tool_use.web_search_requests), ("end_turn", "32 degrees", 1))

    def test_failures_come_back_as_the_anthropic_sdks_own_exceptions(self):
        def status(code, message):
            return lambda url, body, t: httpx.Response(code, json={"error": {"message": message, "type": "x"}}, request=httpx.Request("POST", url))

        ask = {"model": "m", "messages": [{"role": "user", "content": "x"}]}
        with mock.patch("core.gpt._send", side_effect=status(429, "slow down")):
            with self.assertRaises(anthropic.RateLimitError) as err:
                gpt.client().messages.create(**ask)
        self.assertEqual((err.exception.status_code, err.exception.message), (429, "slow down"))
        with mock.patch("core.gpt._send", side_effect=status(400, "bad schema")):
            with self.assertRaises(anthropic.BadRequestError):
                gpt.client().messages.create(**ask)
        with mock.patch("core.gpt._send", side_effect=status(503, "down")):
            with self.assertRaises(anthropic.InternalServerError):
                gpt.client().messages.create(**ask)
        with mock.patch("core.gpt._send", side_effect=httpx.ConnectError("no route", request=httpx.Request("POST", "https://api.openai.com/v1/responses"))):
            with self.assertRaises(anthropic.APIConnectionError):
                gpt.client().messages.create(**ask)
        with mock.patch("core.gpt._send", side_effect=httpx.ReadTimeout("slow", request=httpx.Request("POST", "https://api.openai.com/v1/responses"))):
            with self.assertRaises(anthropic.APITimeoutError):
                gpt.client().messages.create(**ask)
        with override_settings(OPENAI_API_KEY=""):
            with self.assertRaises(anthropic.APIConnectionError):
                gpt.client().messages.create(**ask)

    def test_the_brain_modules_get_the_gpt_client_when_gpt_thinks(self):
        from core import act, ai_brain, memory

        old = (ai_brain._client, ai_brain._answer_client, act._client_obj)
        ai_brain._client = ai_brain._answer_client = act._client_obj = None
        try:
            self.assertIsInstance(ai_brain._get_client(), gpt._Client)
            self.assertIsInstance(ai_brain._get_answer_client(), gpt._Client)
            self.assertIsInstance(act._client(), gpt._Client)
            self.assertIsInstance(memory._client(), gpt._Client)
            self.assertTrue(ai_brain.ai_available() and memory.enabled())
            with override_settings(OPENAI_API_KEY="", ANTHROPIC_API_KEY="claude-key"):
                self.assertFalse(ai_brain.ai_available())  # GPT thinks: Claude's key alone is not enough
        finally:
            ai_brain._client, ai_brain._answer_client, act._client_obj = old

    def test_the_quick_text_calls_through_xai_go_to_the_gpt_brain(self):
        schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False}
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: _reply(url, [_text('{"text": "hi"}')])) as send:
            data = xai.responses(model=settings.XAI_COMMAND_MODEL, input="x", instructions="S", json_schema=schema, schema_name="note",
                                 reasoning_effort="none", max_output_tokens=300, timeout=4)
        body = send.call_args.args[1]
        self.assertEqual((body["model"], body["reasoning"], body["max_output_tokens"], body["text"]["format"]["name"]),
                         (settings.JARVIS_AI_COMMAND_MODEL, {"effort": "low"}, 300, "note"))
        self.assertEqual(xai.output_text(data), '{"text": "hi"}')
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: httpx.Response(500, json={"error": {"message": "down"}}, request=httpx.Request("POST", url))):
            with self.assertRaises(xai.XaiError):
                xai.responses(model="grok-4.3", input="x")


class _FakeVoiceSocket:
    """A realtime voice connection that answers each line with two chunks of sound (no network)."""

    def __init__(self):
        self.queue: list[str] = []
        self.closed = False
        self.lines: list[str] = []

    def send(self, raw):
        msg = json.loads(raw)
        if msg.get("type") == "response.create":
            self.lines.append(msg["response"]["input"][0]["content"][0]["text"])
            self.queue += [json.dumps({"type": "response.output_audio.delta", "delta": "AAA="}),
                           json.dumps({"type": "response.output_audio.delta", "delta": "BBB="}),
                           json.dumps({"type": "response.done", "response": {"status": "completed"}})]

    def recv(self, timeout=None):
        return self.queue.pop(0)

    def close(self):
        self.closed = True


@override_settings(OPENAI_API_KEY="sk-test")
class GptVoiceLockTests(SimpleTestCase):
    """11 Dec 2026: lines queued with no limit behind one stuck on a dead socket held every server thread and the VPS
    hung for 40 minutes. A line now waits TTS_WAIT_SECONDS for the shared connection, then speaks on its own."""

    def setUp(self):
        gpt._tts_ws, gpt._tts_key = None, None

    def tearDown(self):
        gpt._tts_ws, gpt._tts_key = None, None

    def test_a_line_speaks_on_the_shared_connection_and_keeps_it_open(self):
        shared = _FakeVoiceSocket()
        with mock.patch("core.gpt._tts_connect", return_value=shared) as connect:
            self.assertEqual(len(list(gpt.tts_stream("पहली लाइन"))), 2)
            self.assertEqual(len(list(gpt.tts_stream("दूसरी लाइन"))), 2)
        self.assertEqual(connect.call_count, 1)  # one connection for both lines
        self.assertEqual(shared.lines, ["पहली लाइन", "दूसरी लाइन"])
        self.assertFalse(shared.closed)
        self.assertFalse(gpt._tts_lock.locked())

    def test_a_line_never_waits_long_behind_a_stuck_one_and_speaks_on_its_own_connection(self):
        own = _FakeVoiceSocket()
        gpt._tts_lock.acquire()  # a line stuck on a dead socket holds the shared connection
        try:
            with mock.patch.object(gpt, "TTS_WAIT_SECONDS", 0.05), mock.patch("core.gpt._tts_connect", return_value=own):
                chunks = list(gpt.tts_stream("जी, बताइए।"))
        finally:
            gpt._tts_lock.release()
        self.assertEqual(len(chunks), 2)
        self.assertEqual(own.lines, ["जी, बताइए।"])
        self.assertTrue(own.closed)        # its own connection is closed after the line
        self.assertIsNone(gpt._tts_ws)     # the shared one is left as it was

    def test_a_line_on_its_own_connection_that_fails_raises_for_the_caller_to_fall_back(self):
        gpt._tts_lock.acquire()
        try:
            with mock.patch.object(gpt, "TTS_WAIT_SECONDS", 0.05), \
                    mock.patch("core.gpt._tts_connect", side_effect=OSError("connection refused")):
                with self.assertRaises(gpt.GptError):
                    list(gpt.tts_stream("हाँ"))
        finally:
            gpt._tts_lock.release()

    def test_the_shared_connection_is_let_go_when_the_phone_stops_listening(self):
        shared = _FakeVoiceSocket()
        with mock.patch("core.gpt._tts_connect", return_value=shared):
            stream = gpt.tts_stream("लंबी लाइन")
            next(stream)
            stream.close()  # the phone hung up mid-sentence
        self.assertTrue(shared.closed)
        self.assertIsNone(gpt._tts_ws)
        self.assertFalse(gpt._tts_lock.locked())


class GptVoiceNameTests(SimpleTestCase):
    @override_settings(OPENAI_TTS_VOICE="cedar")
    def test_the_settings_names_map_onto_openai_voices(self):
        self.assertEqual([gpt.voice_name(n) for n in ("naksh", "rex", "leo", "marin", "", None, "unknown")],
                         ["cedar", "ash", "echo", "marin", "cedar", "cedar", "cedar"])


@override_settings(OPENAI_API_KEY="sk-test", JARVIS_VOICE_PROVIDER="openai", JARVIS_AI_PROVIDER="openai", XAI_API_KEY="",
                   OPENAI_BASE_URL="https://api.openai.com/v1")
class GptVoiceTests(BaseCase):
    def test_the_live_line_opens_on_openai_with_its_own_session_shape(self):
        secret = {"value": "ek_short", "expires_at": 1795081648, "session": {}}
        with mock.patch("core.gpt._send", side_effect=lambda url, body, t: httpx.Response(200, json=secret, request=httpx.Request("POST", url))) as send:
            r = self.md_client.get("/api/v1/assistant/live/session/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(send.call_args.args[0], "https://api.openai.com/v1/realtime/client_secrets")
        self.assertEqual(send.call_args.args[1], {"expires_after": {"anchor": "created_at", "seconds": livevoice_token_seconds()},
                                                  "session": {"type": "realtime", "model": "gpt-realtime-2.1"}})
        self.assertEqual((body["token"], body["url"]), ("ek_short", "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"))
        sess = body["session"]
        self.assertEqual((sess["type"], sess["model"], sess["output_modalities"], sess["tool_choice"]), ("realtime", "gpt-realtime-2.1", ["audio"], "auto"))
        self.assertIn("JARVIS", sess["instructions"])
        self.assertTrue(sess["tools"] and all(t["type"] == "function" for t in sess["tools"]))  # the line knows functions only: no web_search
        self.assertEqual(sess["audio"]["input"]["turn_detection"]["type"], "semantic_vad")  # the turn ends with the thought, not a pause
        self.assertFalse(sess["audio"]["input"]["turn_detection"]["create_response"])        # the model never answers by itself
        self.assertEqual((body["manual_turns"], body["route_tool"], body["transcript_direct"]), (True, "", False))  # the phone asks; no act brain in this test
        self.assertEqual(sess["audio"]["input"]["noise_reduction"], {"type": "near_field"})
        self.assertEqual(sess["audio"]["input"]["format"], {"type": "audio/pcm", "rate": 24000})
        self.assertEqual(sess["audio"]["input"]["transcription"]["model"], "gpt-transcribe")
        self.assertIn("Priya", sess["audio"]["input"]["transcription"]["prompt"])
        self.assertEqual(sess["audio"]["output"], {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "cedar"})  # Naksh → the nearest
        self.assertNotIn("voice", sess)              # the Grok shape's top-level keys are gone
        self.assertNotIn("turn_detection", sess)
        self.assertNotIn("sk-test", json.dumps(body))

    def test_the_spoken_line_streams_from_the_gpt_voice_through_the_speak_endpoint(self):
        def fake(text, *, voice=None, sample_rate=24000):
            yield b"\x01\x02" * 50

        with mock.patch("core.gpt.tts_stream", side_effect=fake) as stream:
            r = self.md_client.post("/api/v1/assistant/speak/", {"text": "जी सर?", "lang": "hi", "format": "pcm"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), b"\x01\x02" * 50)
        self.assertEqual((stream.call_args.args[0], stream.call_args.kwargs["voice"]), ("जी सर?", "naksh"))  # the Settings name; gpt maps it

        def broken(text, **kwargs):
            raise gpt.GptError(502, "voice stream failed")
            yield b""  # pragma: no cover

        # Unreachable before any sound: a clean 502, so the phone uses its own voice for this sentence.
        with mock.patch("core.gpt.tts_stream", side_effect=broken):
            self.assertEqual(self.md_client.post("/api/v1/assistant/speak/", {"text": "Done.", "format": "pcm"}, format="json").status_code, 502)
        # The whole line at once is a WAV file (a caller that does not stream).
        with mock.patch("core.gpt.tts_stream", side_effect=fake):
            r = self.md_client.post("/api/v1/assistant/speak/", {"text": "Done."}, format="json")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "audio/wav"))
        self.assertTrue(r.content.startswith(b"RIFF") and r.content.endswith(b"\x01\x02" * 50))
        self.assertEqual(len(r.content), 44 + 100)
        # Without the OpenAI key the voice is off, whatever the Grok key says.
        with override_settings(OPENAI_API_KEY="", XAI_API_KEY="xai-test"):
            r = self.md_client.post("/api/v1/assistant/speak/", {"text": "Hello"}, format="json")
        self.assertEqual((r.status_code, r.json()["code"]), (503, "voice_off"))


def livevoice_token_seconds() -> int:
    from core import livevoice

    return livevoice.TOKEN_SECONDS
