"""core/ollama.py (8 Dec 2026): the local model behind the brain's Anthropic-shaped calls, the choice of brain in
core/brains.py, and the compact prompt and tools core/act.py sends a small local model."""
import json
from unittest import mock

import anthropic
import httpx
from django.test import SimpleTestCase, TestCase, override_settings

from core import act, ai_brain, ask, brains, gpt, ollama, services, xai
from core.models import User

LOCAL = {"JARVIS_AI_PROVIDER": "ollama", "OLLAMA_BASE_URL": "http://127.0.0.1:11434", "OLLAMA_MODEL": "jarvis-brain", "OLLAMA_NUM_CTX": 6144,
         "OLLAMA_KEEP_ALIVE": "24h", "OLLAMA_TIMEOUT_SECONDS": 150, "JARVIS_AI_ENABLED": True, "JARVIS_AI_COMPACT": True,
         "JARVIS_AI_EVIDENCE_CHARS": 3000,
         # As settings resolve them on a server whose .env says ollama: one model for every job (the laptop's .env says
         # openai and CI has no key at all, so the names would otherwise differ from machine to machine).
         "JARVIS_AI_ACT_MODEL": "jarvis-brain", "JARVIS_AI_ACT_READ_MODEL": "jarvis-brain", "JARVIS_AI_ACT_STRONG_MODEL": "jarvis-brain",
         "JARVIS_AI_COMMAND_MODEL": "jarvis-brain", "JARVIS_AI_ASK_MODEL": "jarvis-brain"}
URL = "http://127.0.0.1:11434/api/chat"


def _reply(url: str, content: str = "", tool_calls: list | None = None, done_reason: str = "stop",
           prompt: int = 1018, cached: int = 506, out: int = 37) -> httpx.Response:
    """What the VPS answered on 8 Dec 2026 (the Mansi order), give or take the words."""
    message: dict = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    body = {"model": "jarvis-brain", "created_at": "2026-12-08T05:55:29Z", "message": message, "done": True, "done_reason": done_reason,
            "total_duration": 29_710_741_492, "load_duration": 1_778_384, "prompt_eval_count": prompt, "prompt_eval_cached_count": cached,
            "prompt_eval_duration": 23_740_058_000, "eval_count": out, "eval_duration": 5_936_077_000}
    return httpx.Response(200, json=body, request=httpx.Request("POST", url))


@override_settings(**LOCAL)
class OllamaBrainTests(SimpleTestCase):
    def setUp(self):
        ollama._DOWN["until"] = 0.0  # noqa: SLF001 — a failure in one test must not rest the model for the next

    def test_the_brain_call_is_carried_to_ollama_and_comes_back_in_anthropics_shape(self):
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(url=url, body=body, timeout=timeout)
            return _reply(url, tool_calls=[{"id": "call_a5", "function": {"index": 0, "name": "give_work",
                                                                            "arguments": {"person": "Mansi", "what": "office aana", "when": "2026-12-09T10:00:00"}}}])

        with mock.patch("core.ollama._send", side_effect=send):
            r = ollama.client(150).messages.create(
                model="gpt-6.2-astra", max_tokens=700,
                system=[{"type": "text", "text": "You are JARVIS.", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "<memory>likes tea</memory>"}],
                messages=[
                    {"role": "user", "content": [{"type": "text", "text": "<turn>Sharma wali meeting 7 baje</turn>"}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "toolu_1", "name": "search", "input": {"words": "Sharma"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": '[{"id": 1}]', "cache_control": {"type": "ephemeral"}}]},
                ],
                tools=[{"name": "search", "description": "find", "input_schema": {"type": "object", "properties": {"words": {"type": "string"}}}},
                       {"type": "web_search_20260209", "name": "web_search", "max_uses": 3}],
                output_config={"effort": "low"})
        body = sent["body"]
        self.assertEqual((sent["url"], sent["timeout"]), (URL, 150))
        self.assertEqual(body["model"], "jarvis-brain")  # one local model, whatever model the caller named
        self.assertIs(body["think"], False)
        self.assertIs(body["stream"], False)
        self.assertEqual(body["keep_alive"], "24h")
        self.assertEqual(body["options"], {"num_ctx": 6144, "num_predict": 700, "temperature": ollama.TEMPERATURE})
        self.assertNotIn("format", body)
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "You are JARVIS.\n\n<memory>likes tea</memory>"},
            {"role": "user", "content": "<turn>Sharma wali meeting 7 baje</turn>"},
            {"role": "assistant", "content": "ok", "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "search", "arguments": {"words": "Sharma"}}}]},
            {"role": "tool", "tool_name": "search", "tool_call_id": "toolu_1", "content": '[{"id": 1}]'},
        ])
        self.assertEqual(body["tools"], [{"type": "function", "function": {"name": "search", "description": "find",
                                                                             "parameters": {"type": "object", "properties": {"words": {"type": "string"}}}}}])
        # ... and the answer in the shape the brain modules read
        self.assertEqual(r.stop_reason, "tool_use")
        call = r.content[0]
        args = {"person": "Mansi", "what": "office aana", "when": "2026-12-09T10:00:00"}
        self.assertEqual((call.type, call.id, call.name, call.input), ("tool_use", "call_a5", "give_work", args))
        self.assertEqual(call.model_dump(), {"type": "tool_use", "id": "call_a5", "name": "give_work", "input": args})
        self.assertEqual((r.usage.input_tokens, r.usage.cache_read_input_tokens, r.usage.output_tokens), (512, 506, 37))
        self.assertEqual(r.model, "jarvis-brain")
        self.assertEqual((ollama.LAST["read_ms"], ollama.LAST["write_ms"], ollama.LAST["cached_tokens"]), (23740, 5936, 506))
        self.assertIn("read 1018 tokens (506 cached) in 23740 ms", ollama.describe())

    def test_a_plain_answer_a_cut_off_answer_no_tools_on_answer_now_and_a_schema(self):
        with mock.patch("core.ollama._send", side_effect=lambda url, body, timeout: _reply(url, content='{"say": "जी।"}')):
            r = ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "hmm"}])
        self.assertEqual((r.stop_reason, r.content[0].type, r.content[0].text), ("end_turn", "text", '{"say": "जी।"}'))
        self.assertEqual(r.content[0].model_dump(), {"type": "text", "text": '{"say": "जी।"}'})
        with mock.patch("core.ollama._send", side_effect=lambda url, body, timeout: _reply(url, content="half", done_reason="length")):
            r = ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "hmm"}])
        self.assertEqual(r.stop_reason, "max_tokens")
        bodies: list[dict] = []

        def send(url, body, timeout):
            bodies.append(body)
            return _reply(url, content="{}")

        schema = {"type": "object", "properties": {"intent": {"type": "string"}}, "required": ["intent"], "additionalProperties": False}
        tools = [{"name": "diary", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
        with mock.patch("core.ollama._send", side_effect=send):
            # "answer now, no lookups" (tool_choice none): the tools STAY in the prompt (they are the cached prefix; without
            # them the model would read everything again), the caller's note does the telling
            r = ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}], tools=tools, tool_choice={"type": "none"})
            # a JSON schema constrains the answer ...
            ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}],
                                            output_config={"format": {"type": "json_schema", "name": "cmd", "schema": schema}})
            # ... never together with tools (a tool call is not that JSON)
            ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}], tools=tools,
                                            output_config={"format": {"type": "json_schema", "name": "cmd", "schema": schema}})
        self.assertIn("tools", bodies[0])
        self.assertNotIn("format", bodies[0])
        self.assertEqual(r.stop_reason, "end_turn")
        self.assertEqual(bodies[1]["format"], schema)
        self.assertIn("tools", bodies[2])
        self.assertNotIn("format", bodies[2])
        # told to answer, it reached for a tool anyway: the call is dropped and its words stand
        with mock.patch("core.ollama._send", side_effect=lambda url, body, timeout: _reply(
                url, content='{"say": "तीन काम हैं।"}', tool_calls=[{"id": "c9", "function": {"name": "diary", "arguments": {}}}])):
            r = ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}], tools=tools, tool_choice={"type": "none"})
        self.assertEqual((r.stop_reason, [b.type for b in r.content]), ("end_turn", ["text"]))

    def test_failures_come_back_as_the_anthropic_classes(self):
        cases = [
            (httpx.ConnectError("refused", request=httpx.Request("POST", URL)), anthropic.APIConnectionError),
            (httpx.ReadTimeout("slow", request=httpx.Request("POST", URL)), anthropic.APITimeoutError),
            (httpx.Response(404, json={"error": "model 'jarvis-brain' not found"}, request=httpx.Request("POST", URL)), anthropic.NotFoundError),
            (httpx.Response(500, json={"error": "llama runner process has terminated"}, request=httpx.Request("POST", URL)), anthropic.InternalServerError),
        ]
        for outcome, expected in cases:
            def send(url, body, timeout, outcome=outcome):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            ollama._DOWN["until"] = 0.0  # noqa: SLF001 — each case on its own (a failure rests the model, see below)
            with mock.patch("core.ollama._send", side_effect=send), self.assertRaises(expected):
                ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}])
        self.assertIn("terminated", ollama.LAST["error"])
        # Out of reach (10 Dec 2026): after a timeout the next call fails at once, with no wait; an answer clears it.
        ollama._DOWN["until"] = 0.0  # noqa: SLF001
        with mock.patch("core.ollama._send", side_effect=httpx.ReadTimeout("slow", request=httpx.Request("POST", URL))) as send:
            for _ in range(2):
                with self.assertRaises((anthropic.APITimeoutError, anthropic.APIConnectionError)):
                    ollama.client().messages.create(model="x", messages=[{"role": "user", "content": "a"}])
        self.assertEqual(send.call_count, 1)
        self.assertTrue(ollama.down())
        ollama._DOWN["until"] = 0.0  # noqa: SLF001

    def test_brains_picks_the_provider_and_the_local_brain_needs_no_key(self):
        self.assertIsInstance(brains.client(5), ollama._Client)  # noqa: SLF001
        self.assertEqual(brains.client(5).messages._timeout, 150)  # noqa: SLF001 — never less than the slow model's own timeout
        self.assertEqual(brains.client(400).messages._timeout, 400)  # noqa: SLF001
        self.assertTrue(brains.local())
        self.assertEqual(ai_brain.ai_key(), "local")
        self.assertTrue(ai_brain.ai_available())
        self.assertTrue(brains.describe().startswith("local · on (jarvis-brain at http://127.0.0.1:11434)"))
        with override_settings(JARVIS_AI_PROVIDER="openai", OPENAI_API_KEY="sk-test"):
            self.assertIsInstance(brains.client(5), gpt._Client)  # noqa: SLF001
            self.assertEqual(ai_brain.ai_key(), "sk-test")
        with override_settings(JARVIS_AI_PROVIDER="anthropic", ANTHROPIC_API_KEY="sk-ant"):
            self.assertIsInstance(brains.client(5), anthropic.Anthropic)

    def test_the_responses_shape_for_the_notes_goes_to_the_local_model_too(self):
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(body=body, timeout=timeout)
            return _reply(url, content='{"text": "Sir ne kaha", "text_hi": "सर ने कहा"}')

        with mock.patch("core.ollama._send", side_effect=send):
            data = xai.responses(model="grok-4.3", reasoning_effort="none", instructions="You write notes.", input="<facts>x</facts>",
                                 json_schema={"type": "object", "properties": {"text": {"type": "string"}}}, max_output_tokens=300, timeout=4)
        self.assertEqual(sent["body"]["messages"], [{"role": "system", "content": "You write notes."}, {"role": "user", "content": "<facts>x</facts>"}])
        self.assertEqual(sent["body"]["format"], {"type": "object", "properties": {"text": {"type": "string"}}})
        self.assertEqual((sent["body"]["options"]["num_predict"], sent["timeout"], sent["body"]["think"]), (300, 4, False))
        self.assertEqual(json.loads(xai.output_text(data))["text"], "Sir ne kaha")
        self.assertEqual(data["usage"]["input_tokens"], 1018)
        # a failure is xai's own error, as its callers (core/compose.py) expect
        with mock.patch("core.ollama._send", side_effect=httpx.ConnectError("down", request=httpx.Request("POST", URL))), \
                self.assertRaises(xai.XaiError):
            xai.responses(model="grok-4.3", input="x")
        ollama._DOWN["until"] = 0.0  # noqa: SLF001 — the failure above rested the model
        # tool calls in the Responses shape, for the checks that read function_calls
        with mock.patch("core.ollama._send", side_effect=lambda url, body, timeout: _reply(
                url, tool_calls=[{"id": "c1", "function": {"name": "find_person", "arguments": {"name": "Mansi"}}}])):
            data = xai.responses(model="grok-4.3", input=[{"role": "user", "content": "Mansi ka number"}],
                                 tools=[{"type": "function", "name": "find_person", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}])
        self.assertEqual(xai.function_calls(data), [{"call_id": "c1", "name": "find_person", "arguments": {"name": "Mansi"}}])


@override_settings(**LOCAL)
class LocalBrainStandsAloneTests(SimpleTestCase):
    """The act path is the one user of the slow local model: the other readers never touch it (8 Dec 2026, the first
    real test: fallbacks after a timed-out turn pushed the act prompt out of the cache, and every sentence read it cold)."""

    def test_the_command_reader_and_the_answer_path_stand_aside(self):
        with mock.patch("core.ollama._send") as send:
            cmd = ai_brain.interpret("Mansi ko kal office aana hai", {"now": "x"}, ["Mansi"], has_pending_requests=False)
            answer = ask.try_answer(object(), "aaj kya hai", {}, True, None, "Sir", "सर")
        send.assert_not_called()
        self.assertEqual((cmd["engine"], cmd["ai_failed"]), ("rules", True))  # a rough reading, marked as such, never a task
        self.assertIsNone(answer)
        # On GPT the reader still asks the model (the client is a module-level cache, so it is stubbed, not the HTTP call)
        boom = mock.Mock()
        boom.messages.create.side_effect = RuntimeError("stop")
        with override_settings(JARVIS_AI_PROVIDER="openai", OPENAI_API_KEY="sk-test"), mock.patch("core.ai_brain._get_client", return_value=boom):
            with self.assertRaises(RuntimeError):
                ai_brain.interpret("x", {}, [], has_pending_requests=False)

    def test_warming_reads_the_prefix_with_one_throwaway_word(self):
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(url=url, body=body, timeout=timeout)
            return _reply(url, content="ok", prompt=5120, cached=0, out=1)

        with mock.patch("core.ollama._send", side_effect=send):
            stats = brains.warm("You are JARVIS.\n\n<memory>likes tea</memory>", [{"name": "diary", "description": "d", "input_schema": {"type": "object", "properties": {}}}])
        body = sent["body"]
        self.assertEqual(sent["timeout"], 600)
        self.assertEqual(body["messages"], [{"role": "system", "content": "You are JARVIS.\n\n<memory>likes tea</memory>"}, {"role": "user", "content": "ok"}])
        self.assertEqual(body["options"]["num_predict"], 1)
        self.assertIs(body["think"], False)
        self.assertEqual(body["tools"][0]["function"]["name"], "diary")
        self.assertEqual(stats, {"prompt_tokens": 5120, "cached_tokens": 0, "read_ms": 23740, "total_ms": 29710})
        with override_settings(JARVIS_AI_PROVIDER="openai", OPENAI_API_KEY="sk-test"):
            self.assertIsNone(brains.warm("x", []))  # nothing to warm on GPT


@override_settings(**LOCAL)
class WarmLocalBrainTests(TestCase):
    def test_the_prefix_warmed_is_the_prefix_a_turn_sends(self):
        md = User.objects.create_user("md", password="md-pass-12345", role=User.Role.MD, display_name="Sir")
        sent: dict = {}

        def send(url, body, timeout):
            sent.update(body=body)
            return _reply(url, content="ok", prompt=5120, cached=0, out=1)

        with mock.patch("core.ollama._send", side_effect=send):
            stats = act.warm_local_brain()
        self.assertEqual(stats["prompt_tokens"], 5120)
        system = sent["body"]["messages"][0]["content"]
        address = services.address_of(md)
        expected = act.COMPACT_SYSTEM_PROMPT.format(reader=services.role_label(md), address=address, address_hi=services.address_hi_of(md))
        expected = expected.replace(act._ESCALATE_RULE, act._NO_ESCALATE_RULE)  # noqa: SLF001 — one model reads every turn
        self.assertTrue(system.startswith(expected), "the warmed prompt is the compact prompt as _run sends it")
        self.assertEqual([t["function"]["name"] for t in sent["body"]["tools"]], [t["name"] for t in act._tools()])  # noqa: SLF001
        with override_settings(JARVIS_AI_PROVIDER="openai", OPENAI_API_KEY="sk-test"):
            self.assertIsNone(act.warm_local_brain())


@override_settings(**LOCAL)
class CompactBrainTests(SimpleTestCase):
    def test_the_compact_prompt_and_tools_are_a_fraction_of_the_full_ones(self):
        self.assertTrue(act.compact())
        prompt = act.COMPACT_SYSTEM_PROMPT.format(reader="the MD", address="Sir", address_hi="सर")
        self.assertLess(len(prompt), len(act.ACT_SYSTEM_PROMPT) // 3)
        self.assertIn(act._ESCALATE_RULE, prompt)  # noqa: SLF001 — the "same model reads every turn" swap in _run finds its sentence
        self.assertIn('{"say": "...", "about": ["id", ...], "show": "", "show_params": {}, "learned": ""}', prompt)
        self.assertIn('"Sir, phir se boliye."', prompt)
        tools = act._tools()  # noqa: SLF001
        names = {t["name"] for t in tools}
        self.assertEqual(names - {"send_whatsapp"}, set(act.COMPACT_TOOL_NAMES) - {"send_whatsapp"})
        self.assertNotIn("make_room", names)
        full_by_name = {t["name"]: t for t in act.TOOLS}
        for t in tools:
            self.assertLessEqual(len(t["description"]), act.COMPACT_DESCRIPTION_CHARS + 1, t["name"])
            props = t["input_schema"].get("properties", {})
            self.assertNotIn("said_if_done_hi", props)
            # the parameters are the real ones (names, enums, required): the brain's writes still get what they need
            self.assertEqual(set(props), set(full_by_name[t["name"]]["input_schema"].get("properties", {})) - {"said_if_done_hi"}, t["name"])
            self.assertEqual(t["input_schema"].get("required"), full_by_name[t["name"]]["input_schema"].get("required"), t["name"])
        # About half the full set (10.5k of 20k chars on 8 Dec 2026): the schemas themselves are most of it, the descriptions were the rest
        self.assertLess(len(json.dumps(tools, ensure_ascii=False)), len(json.dumps(act.TOOLS, ensure_ascii=False)) * 0.6)
        kind = next(t for t in tools if t["name"] == "create_item")["input_schema"]["properties"]["kind"]
        self.assertEqual(kind["enum"], list(act._KINDS))  # noqa: SLF001
        # the full brain is untouched
        with override_settings(JARVIS_AI_COMPACT=False):
            self.assertEqual([t["name"] for t in act._tools() if t["name"] != "send_whatsapp"],  # noqa: SLF001
                             [t["name"] for t in act.TOOLS if t["name"] != "send_whatsapp"])

    def test_the_caps_follow_the_compact_switch(self):
        self.assertEqual((act._lim("OPEN_ITEMS_PER_LIST"), act._lim("MAX_TOKENS"), act._lim("WINDOW_TURNS"), act._lim("KEEP_TURNS"),  # noqa: SLF001
                          act._lim("MAX_ROUNDS"), act._lim("TOOL_RESULT_CHARS"), act._lim("TIME_BUDGET_SECONDS")), (6, 700, 4, 2, 4, 2500, 45))  # noqa: SLF001
        with override_settings(JARVIS_AI_COMPACT=False):
            self.assertEqual((act._lim("OPEN_ITEMS_PER_LIST"), act._lim("MAX_TOKENS"), act._lim("MAX_ROUNDS")), (14, 2500, 8))  # noqa: SLF001
            with mock.patch("core.act.OPEN_ITEMS_PER_LIST", 1):
                self.assertEqual(act._lim("OPEN_ITEMS_PER_LIST"), 1)  # noqa: SLF001 — tests that patch the module's own value still rule
