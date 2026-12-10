"""The reader (core/reader.py, 10 Dec 2026): one short call to the local model for what is wanted and its words, done
by the lanes. The model is replaced here by its reading (reader._ask), so these run with no Ollama: what code does with
a reading, what it refuses to do, and that only what needs judgment reaches the full brain."""
import logging
from datetime import time, timedelta
from unittest import mock

from django.test import SimpleTestCase, override_settings

from core import assistant, ollama, reader, services
from core import timeutils as tu
from core.models import BrainThread, Kind, Priority, PrivateTask, Status
from core.tests import BaseCase, _workday

LOCAL = {"JARVIS_AI_PROVIDER": "ollama", "JARVIS_LANES": True, "JARVIS_READER": True}


def _reads(reading: dict | None):
    return mock.patch("core.reader._ask", return_value=reading)


@override_settings(**LOCAL)
class ReaderTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.day = _workday(2)
        self.sharma = services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                            "due_date": self.day, "due_time": time(10, 0), "duration_minutes": 45})
        self.demat = services.create_private_task(self.md, {"title": "Demat format update karna", "kind": Kind.TASK, "priority": Priority.NORMAL})

    def test_a_meeting_read_is_booked_by_the_lane_and_the_thread_keeps_his_words(self):
        said = f"Mehta ji se {self.day:%A} 11 bje milna hai, ek meeting fix kro"
        with _reads({"intent": "meeting", "who": "Mehta ji", "when": f"{self.day:%A} 11 baje", "kind": "meeting"}):
            d = reader.read(self.md, said)
        self.assertEqual(d["engine"], "reader")
        meeting = next(m for m in PrivateTask.objects.filter(owner=self.md, kind=Kind.MEETING, due_date=self.day) if m.title == "Meeting with Mehta ji")
        self.assertEqual(tu.to_local(meeting.due_at).strftime("%H:%M"), "11:00")
        row = BrainThread.objects.get(user=self.md, day=tu.today_local())
        self.assertIn(said, row.messages_json)                          # his words in the thread
        self.assertNotIn("ke saath meeting rakh do", row.messages_json)  # not the lane's

    def test_his_typo_after_the_name_does_not_stop_the_booking(self):
        said = f"{self.day:%A} 10 bje aakash k satg meeting rkhdo"
        with _reads({"intent": "meeting", "who": "aakash k satg", "when": f"{self.day:%A} 10 baje", "kind": "meeting", "say": ""}):
            d = reader.read(self.md, f"{self.day:%A} 4 bje aakash k satg meeting rkhdo".replace("4 bje", "4 bje"))
        self.assertIsNone(d)  # the time read (10) is not the time said (4): refused
        with _reads({"intent": "meeting", "who": "aakash k satg", "when": f"{self.day:%A} 11 baje", "kind": "meeting", "say": ""}):
            d = reader.read(self.md, said.replace("10 bje", "11 bje"))
        self.assertEqual(d["engine"], "reader")
        self.assertTrue(any(m.title == "Meeting with aakash" or m.title.lower() == "meeting with aakash"
                            for m in PrivateTask.objects.filter(owner=self.md, kind=Kind.MEETING, due_date=self.day)))

    def test_item_questions_moves_and_done_through_the_lanes(self):
        with _reads({"intent": "item_question", "target": "Sharma ji", "ask": "when"}):
            d = reader.read(self.md, "woh Sharma ji wali meeting kitne bje ki h yaar")
        self.assertIn("Meeting with Sharma ji", d["reply_en"])
        with _reads({"intent": "move", "target": "Demat", "when": "subah 9 baje"}):
            d = reader.read(self.md, "Demat wala kaam subah 9 baje pe daal dena")
        self.assertEqual(tu.to_local(PrivateTask.objects.get(pk=self.demat.pk).due_at).strftime("%H:%M"), "09:00")
        with _reads({"intent": "done", "target": "isko"}):
            d = reader.read(self.md, "haan woh wala ho gaya hai")
        self.assertEqual(PrivateTask.objects.get(pk=self.demat.pk).status, Status.COMPLETED)  # "isko" = the one just moved

    def test_his_words_back_are_never_the_reply_and_cal_is_kal(self):
        # 10 Dec 2026, his phone: "kaise ho tum" was answered "कैसे हो तुम"; "meri cal kitni meeting hai" was read as
        # the calendar and today was answered for tomorrow.
        with _reads({"intent": "chat", "say": "कैसे हो तुम"}):
            self.assertIsNone(reader.read(self.md, "kaise ho tum"))  # the full brain answers instead
        with _reads({"intent": "chat", "say": "Hello"}):
            self.assertEqual(reader.read(self.md, "Hello")["reply_en"], "Hello")  # one word back is a fine reply
        from core import hinglish  # noqa: PLC0415
        self.assertEqual(hinglish.normalise("main bhi theek hun Meri cal Kitni meeting hai"), "main bhi theek hoon Meri kal Kitni meeting hai")
        with _reads({"intent": "list", "day": "kal", "what": "meetings", "say": ""}) as read, mock.patch("core.act.run") as brain:
            d = assistant.build_draft(self.md, "main bhi theek hun Meri cal Kitni meeting hai aur kis time hai sab Mujhe Batao detail mein")
        brain.assert_not_called()
        self.assertIn("kal", read.call_args.args[0])  # the reader got "kal", never "cal"
        self.assertEqual(d["engine"], "reader")

    def test_small_talk_is_answered_in_the_same_call(self):
        with _reads({"intent": "chat", "say": "Hi Sir, main theek hoon, aap kaise hain?"}):
            d = reader.read(self.md, "hi jarvis kaise ho")
        self.assertEqual((d["engine"], d["reply_en"]), ("reader", "Hi Sir, main theek hoon, aap kaise hain?"))

    def test_what_the_reader_never_does(self):
        cases = [
            ("other", "Mansi ka kaam dekh ke batao sabse zaroori kya hai aur kyun", {"intent": "other"}),
            ("a person not said", "kal 10 baje meeting rakh do", {"intent": "meeting", "who": "Sharma ji", "when": "kal 10 baje"}),
            ("a time not said", "Verma ji ke saath meeting rakh do", {"intent": "meeting", "who": "Verma ji", "when": "kal 10 baje"}),
            ("a no", "Sharma ji wali meeting cancel mat karna", {"intent": "cancel", "target": "Sharma ji"}),
            ("done with no done", "Demat wala kab tak hoga", {"intent": "done", "target": "Demat"}),
            ("an item not said", "woh wali cancel kar do", {"intent": "cancel", "target": "Verma ji"}),
            ("a number not said", "Aakash ko whatsapp karo ki hi", {"intent": "whatsapp", "who": "9876543210", "what": "hi"}),
            ("no reading", "kuch bhi", None),
        ]
        before = PrivateTask.objects.filter(owner=self.md).count()
        for why, said, reading in cases:
            with _reads(reading):
                self.assertIsNone(reader.read(self.md, said), why)
        self.assertNotEqual(PrivateTask.objects.get(pk=self.sharma.pk).status, Status.CANCELLED)
        self.assertEqual(PrivateTask.objects.filter(owner=self.md).count(), before)  # nothing written

    def test_the_phone_path_lanes_then_reader_then_the_full_brain(self):
        said = "Mehta ji se kal 11 baje milna hai fix kr do"
        with _reads({"intent": "meeting", "who": "Mehta ji", "when": "kal 11 baje"}) as read, mock.patch("core.act.run") as brain:
            d = assistant.build_draft(self.md, said)
        read.assert_called_once()
        brain.assert_not_called()
        self.assertEqual(d["engine"], "reader")
        with _reads({"intent": "other"}), mock.patch("core.act.enabled", return_value=True), \
                mock.patch("core.act.run", return_value={"engine": "act", "spoken_reply": "x"}) as brain:
            assistant.build_draft(self.md, "Mansi ka kaam dekh ke batao sabse zaroori kya hai aur kyun")
        brain.assert_called_once()
        with _reads({"intent": "chat", "say": "x"}) as read:
            assistant.build_draft(self.md, "kal kitni meetings hain")  # a lane's sentence: the reader is not asked
        read.assert_not_called()

    def test_a_model_out_of_reach_gets_the_honest_line_at_once_and_is_not_waited_on_again(self):
        # 10 Dec 2026: the Mac slept, the tunnel stayed half open, every call waited out its timeout.
        import httpx  # noqa: PLC0415
        ollama._DOWN["until"] = 0.0  # noqa: SLF001
        with mock.patch("core.ollama._send", side_effect=httpx.ReadTimeout("no answer")) as send, mock.patch("core.act.run") as brain:
            d = reader.read(self.md, "hi jarvis")
            d2 = reader.read(self.md, "hello")
        self.assertEqual(send.call_count, 1)  # the second call failed at once, no wait
        brain.assert_not_called()
        for draft in (d, d2):
            self.assertIn("मॉडल से जुड़ नहीं पा रहा", draft["reply_hi"])
            self.assertEqual(draft["engine"], "reader")
        self.assertTrue(ollama.down())
        ollama._DOWN["until"] = 0.0  # noqa: SLF001

    def test_several_questions_in_one_sentence_one_reply_one_exchange(self):
        services.add_contact(self.md, "Aakash", "designer", "70561 23456")
        reading = {"intent": "number", "who": "Aakash", "say": "",
                   "also": [{"intent": "item_question", "target": "Sharma ji", "ask": "when"}]}
        said = "Aakash ka number batao aur Sharma ji wali meeting kab hai"
        with _reads(reading), mock.patch("core.act.run") as brain:
            d = reader.read(self.md, said)
        brain.assert_not_called()
        self.assertIn("70561 23456", d["reply_en"])
        self.assertIn("Meeting with Sharma ji", d["reply_en"])
        row = BrainThread.objects.get(user=self.md, day=tu.today_local())
        self.assertEqual(row.messages_json.count("<said>"), 1)  # one exchange, his words
        # A change among several parts: the full brain, nothing done.
        with _reads({"intent": "number", "who": "Aakash", "say": "", "also": [{"intent": "cancel", "target": "Sharma ji"}]}):
            self.assertIsNone(reader.read(self.md, "Aakash ka number batao aur Sharma ji wali cancel kar do"))
        self.assertNotEqual(PrivateTask.objects.get(pk=self.sharma.pk).status, Status.CANCELLED)

    def test_two_meetings_at_once_are_said_and_haan_moves_one_by_code(self):
        clash = services.create_private_task(self.md, {"title": "Meeting with Aakash", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                      "due_date": self.day, "due_time": time(10, 0), "duration_minutes": 30})
        with mock.patch("core.act.run") as brain:
            d = assistant.build_draft(self.md, f"{self.day:%A} ki meetings batao")
            self.assertIn("both at", d["reply_en"])
            self.assertIn("Shall I move", d["reply_en"])
            r = assistant.build_draft(self.md, "haan")
        brain.assert_not_called()
        self.assertIn("Done:", r["reply_en"])
        moved = [m for m in (self.sharma, clash) if tu.to_local(PrivateTask.objects.get(pk=m.pk).due_at).strftime("%H:%M") != "10:00"]
        self.assertEqual(len(moved), 1)  # exactly one of the two moved, to the free time offered
        # And "nahi" leaves things as they were.
        services.create_private_task(self.md, {"title": "Meeting with Gupta ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                               "due_date": self.day, "due_time": time(10, 0), "duration_minutes": 30})
        with mock.patch("core.act.run"):
            assistant.build_draft(self.md, f"{self.day:%A} ki meetings batao")
            n = assistant.build_draft(self.md, "nahi rehne do")
        self.assertIn("left as it was", n["reply_en"])

    def test_the_reader_never_answers_haan_as_small_talk_while_a_question_waits(self):
        from core.models import PendingAsk  # noqa: PLC0415
        PendingAsk.objects.create(user=self.md, kind="which", spoken="kaunsi?", options=[], plan={}, expires_at=tu.now_local() + timedelta(minutes=5))
        with _reads({"intent": "chat", "say": "Ji Sir"}) as read:
            self.assertIsNone(reader.read(self.md, "pehli wali"))
        read.assert_not_called()

    @override_settings(JARVIS_AI_PROVIDER="openai")
    def test_off_unless_the_brain_is_local(self):
        with _reads({"intent": "chat", "say": "x"}) as read:
            self.assertIsNone(reader.read(self.md, "hi"))
        read.assert_not_called()


class CanonicalTests(SimpleTestCase):
    def test_a_name_ends_where_the_small_words_begin_and_a_reply_is_always_asked_for(self):
        # 10 Dec 2026, his phone: "Kal 10 bje aakash k satg meeting rkhdo" came back with who = "aakash k satg";
        # "Hi" came back as {"intent": "chat"} with no reply.
        b = reader._bare_name  # noqa: SLF001
        self.assertEqual([b(w) for w in ("aakash k satg", "Sharma ji ke saath", "Mehta ji", "R K Sharma", "मानसी के साथ", "98765 43210")],
                         ["aakash", "Sharma ji", "Mehta ji", "R K Sharma", "मानसी", "98765 43210"])
        self.assertIn("say", reader.SCHEMA["required"])

    def test_the_readings_become_the_lanes_sentences(self):
        c = reader.canonical
        self.assertEqual(c("meeting", {"who": "Mansi", "when": "kal subah 10 baje", "kind": ""}), "kal subah 10 baje Mansi ke saath meeting rakh do")
        self.assertEqual(c("meeting", {"who": "Sharma ji", "when": "kal 4 baje", "kind": "call"}), "kal 4 baje Sharma ji ke saath call rakh do")
        self.assertEqual(c("work", {"who": "Nikki", "what": "GST file karna", "when": "kal tak"}), "Nikki ko kal tak GST file karna ka task do")
        self.assertEqual(c("whatsapp", {"who": "9876543210", "what": "hi", "when": ""}), "9876543210 ko whatsapp karo ki hi")
        self.assertEqual(c("move", {"target": "isko", "when": "parso 11 baje"}), "isko parso 11 baje kar do")
        self.assertEqual(c("cancel", {"target": "Verma ji"}), "Verma ji wali cancel kar do")
        self.assertEqual(c("item_question", {"target": "isko", "ask": "with"}), "ye wali kiske saath hai")
        self.assertEqual(c("count", {"day": "kal", "what": "meetings"}), "kal kitni meetings hain")
        self.assertEqual(c("list", {"day": "is hafte", "what": "all"}), "is hafte kya kya hai")
        self.assertEqual(c("free", {"day": "abhi"}), "abhi free hoon kya")


class ClaudeTests(SimpleTestCase):
    """The brain and the reader on Claude (10 Dec 2026, his go): the calls' settings, with stand-in clients, no network."""

    def test_the_brains_round_goes_to_the_beta_endpoint_with_drop_block_fallbacks_and_room(self):
        import anthropic  # noqa: PLC0415
        from core import act  # noqa: PLC0415
        client = anthropic.Anthropic(api_key="test-not-a-key")
        with mock.patch.object(client.beta.messages, "create", return_value="beta") as beta, \
                mock.patch.object(client.messages, "create", return_value="plain") as plain:
            self.assertEqual(act._create(client, "claude-sonnet-5-5", {"tool_choice": {"type": "none"}}, max_tokens=700,  # noqa: SLF001
                                         system=[], messages=[], tools=[], output_config={"effort": "low"}), "beta")
            plain.assert_not_called()
            kw = beta.call_args.kwargs
            self.assertEqual(kw["thinking"], {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}})
            self.assertIn("thinking-binding-controls-2026-08-01", kw["betas"])
            self.assertEqual((kw["extra_body"], kw["max_tokens"], kw["tool_choice"]), ({"fallbacks": "default"}, 4096, {"type": "none"}))
            # Another provider's model through a look-alike client: the plain call, nothing added.
            self.assertEqual(act._create(mock.Mock(**{"messages.create.return_value": "x"}), "jarvis-brain", {}, max_tokens=700), "x")  # noqa: SLF001

    @override_settings(JARVIS_AI_PROVIDER="anthropic", JARVIS_READER=True, JARVIS_READER_MODEL="claude-sonnet-5-5")
    def test_the_readers_call_on_claude(self):
        reply = mock.Mock(stop_reason="end_turn", content=[mock.Mock(type="text", text='{"intent": "next", "say": ""}')],
                          usage=mock.Mock(input_tokens=40, cache_read_input_tokens=1500, cache_creation_input_tokens=0, output_tokens=12))
        client = mock.Mock(**{"messages.create.return_value": reply})
        reader._CLAUDE_CLIENT.clear()  # noqa: SLF001
        with mock.patch("core.brains.client", return_value=client):
            self.assertTrue(reader.enabled())
            self.assertEqual(reader._ask("agli meeting kab h")["intent"], "next")  # noqa: SLF001
        kw = client.messages.create.call_args.kwargs
        self.assertEqual((kw["model"], kw["thinking"]), ("claude-sonnet-5-5", {"type": "between_tools"}))
        self.assertEqual(kw["system"][0]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        self.assertEqual(kw["output_config"]["effort"], "low")
        self.assertIn("agli meeting kab hai", kw["messages"][0]["content"])  # his spelling read as the word
        schema = kw["output_config"]["format"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(schema["properties"]["also"]["items"]["additionalProperties"])
        self.assertNotIn("maxItems", schema["properties"]["also"])
        self.assertEqual(reader.LAST["cached_tokens"], 1500)
        reply.stop_reason = "refusal"
        with mock.patch("core.brains.client", return_value=client):
            self.assertIsNone(reader._ask("agli meeting kab h"))  # noqa: SLF001 — a refusal: the full brain reads it
        reader._CLAUDE_CLIENT.clear()  # noqa: SLF001

    @override_settings(JARVIS_AI_PROVIDER="openai", JARVIS_READER=True)
    def test_not_on_gpt(self):
        self.assertFalse(reader.enabled())


class CacheNoteTests(SimpleTestCase):
    def test_the_log_says_where_the_prompt_stopped_being_the_last_ones(self):
        ollama._PREV.clear()  # noqa: SLF001
        system = {"role": "system", "content": "x" * 50}
        first = {"messages": [system, {"role": "user", "content": "<earlier_today>a</earlier_today>"}, {"role": "user", "content": "<said>1</said>"}]}
        second = {"messages": [system, {"role": "user", "content": "<earlier_today>b</earlier_today>"}, {"role": "user", "content": "<said>2</said>"}]}
        ollama._note_cache(first, {"prompt_eval_count": 8000, "prompt_eval_cached_count": 4500})  # noqa: SLF001
        with self.assertLogs("jarvis.ollama", level=logging.INFO) as logs:
            ollama._note_cache(second, {"prompt_eval_count": 8000, "prompt_eval_cached_count": 4500})  # noqa: SLF001
        self.assertIn("message 1 of 3 (user)", logs.output[0])
        self.assertIn("after <earlier_today>", logs.output[0])
        self.assertNotIn("<said>", logs.output[0])  # the words are never logged
