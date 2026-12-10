"""The act path (25 Nov 2026): the sentence is read by the model with the day's thread in front of it and done through
the tools around the services; the fixed engine reads it only when the model cannot be reached or a card is open on
the phone. The model here is a scripted double; the tools run for real."""
import json
import os
import unittest
from datetime import time, timedelta
from unittest import mock

import anthropic
import httpx
from django.test import override_settings

from core import act, ask, services
from core import timeutils as tu
from core.models import BrainThread, Kind, Priority, PrivateTask, SharedTask, StaffMember, Status, User
from core.tests import BaseCase, _cmd, _workday


class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def model_dump(self, mode="json", exclude_none=True):  # noqa: ARG002 — the SDK's signature
        return dict(self.__dict__)


class _Response:
    def __init__(self, content, stop_reason):
        self.content, self.stop_reason, self.usage = content, stop_reason, None


class _FakeModel:
    """A scripted model. Each step is a list of tool calls [(name, input), ...] or the final answer: a dict, or a
    callable given the results of the last tool round (keyed by tool id "t<round>_<n>")."""

    def __init__(self, *steps):
        self.steps, self.requests, self.round = list(steps), [], 0
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        step = self.steps.pop(0) if self.steps else {"say_en": "Ji.", "say_hi": "", "about": []}
        if callable(step):
            last = kw["messages"][-1]["content"]
            results = {r["tool_use_id"]: json.loads(r["content"]) for r in (last if isinstance(last, list) else [])
                       if isinstance(r, dict) and r.get("type") == "tool_result"}
            step = step(results)
        if isinstance(step, list):
            self.round += 1
            blocks = [_Block(type="tool_use", id=f"t{self.round}_{i}", name=name, input=args) for i, (name, args) in enumerate(step)]
            return _Response(blocks, "tool_use")
        return _Response([_Block(type="text", text=json.dumps(step, ensure_ascii=False))], "end_turn")


class _Down:
    def __init__(self):
        self.messages = self

    def create(self, **kw):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))


@override_settings(JARVIS_AI_ACT_ENABLED=True, JARVIS_AI_ACT_MODEL="claude-sonnet-5-5", JARVIS_AI_ACT_STRONG_MODEL="claude-opus-5-5")
class ActPathTests(BaseCase):  # the model's own reading: the lanes (core/lanes.py) are off under the test runner, tests_lanes has them
    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        self.day = _workday(1)
        self.sharma = services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                             "due_date": self.day, "due_time": time(10, 30), "duration_minutes": 30})
        self.mehta = services.create_private_task(self.md, {"title": "Meeting with Mehta ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                            "due_date": self.day, "due_time": time(16, 0), "duration_minutes": 30})

    def say(self, text, model, brain=None):
        engine = brain if brain is not None else mock.Mock(side_effect=AssertionError("the fixed engine must not read this"))
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", engine):
            r = self.md_client.post("/api/v1/assistant/interpret/", {"text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_a_line_that_claims_a_change_no_tool_made_is_replaced_by_the_honest_one(self):
        # 3 Dec 2026: "मैंने गलती से आकाश वाला 'हाय' अमन को भी भेज दिया" with no send in the turn. The order asked for a change,
        # nothing changed: the line says so, and never the claim.
        model = _FakeModel({"say": "ठीक है, Aman को WhatsApp भेज दिया।", "about": []})
        d = self.say("Aman ko WhatsApp bhej do ki aa jao", model)
        self.assertEqual(d["reply_hi"], f"{services.address_hi_of(self.md)}, यह नहीं हो पाया, कुछ बदला नहीं है। फिर से बोलिए।")
        self.assertFalse(d["booked"])
        # 10 Dec 2026, the local model: "Aakash k saath meeting schedule kro kal 10 bje", no tool, "rakh di" said.
        model = _FakeModel({"say": "कल 10 बजे Aakash के साथ meeting schedule कर दी।", "about": []})
        d = self.say("Aakash k saath meeting schedule kro kal 10 bje", model)
        self.assertEqual(d["reply_hi"], f"{services.address_hi_of(self.md)}, यह नहीं हो पाया, कुछ बदला नहीं है। फिर से बोलिए।")
        # A question's answer with the same words is not touched: nothing was asked to change.
        model = _FakeModel({"say": "हाँ, 11 बजे भेज दिया था।", "about": []})
        d = self.say("kya Aman ko message bhej diya tha?", model)
        self.assertEqual(d["reply_hi"], "हाँ, 11 बजे भेज दिया था।")
        # A change that was made keeps its line.
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "title": "GST review", "said_if_done": "कर दिया: GST review।"})])
        d = self.say("Sharma ji wali meeting ka naam GST review kar do", model)
        self.assertEqual(d["reply_hi"], "कर दिया: GST review।")
        # A yes in other words to what was asked may restate what the last turn did: not a claim (3 Dec 2026, 15:04).
        model = _FakeModel({"say": "निक्की, गौरी, मानसी और काजल को एक-एक टास्क भेज दिया है।", "about": []})
        d = self.say("haan, theek hai, bhej do", model)
        self.assertEqual(d["reply_hi"], "निक्की, गौरी, मानसी और काजल को एक-एक टास्क भेज दिया है।")

    def test_a_question_asked_again_in_other_words_is_answered_at_once(self):
        # 3 Dec 2026: the same answer within ten minutes, no model round; a write empties the memory.
        act._answers.clear()  # noqa: SLF001
        model = _FakeModel({"say": "आपके कुल 7,026 पार्टनर्स हैं।", "about": []})
        d = self.say("mere total partners kitne hain", model)
        self.assertEqual((d["reply_hi"], len(model.requests)), ("आपके कुल 7,026 पार्टनर्स हैं।", 1))
        never = mock.Mock(side_effect=AssertionError("the model must not be asked again"))
        never.messages = never
        d = self.say("कितने पार्टनर्स हैं", never)
        self.assertEqual((d["reply_hi"], d.get("repeat"), d["transcript"]), ("आपके कुल 7,026 पार्टनर्स हैं।", True, "कितने पार्टनर्स हैं"))
        d = self.say("partners kitne hai bhai", never)
        self.assertTrue(d.get("repeat"))
        row = BrainThread.objects.get(user=self.md, day=tu.today_local())
        self.assertIn("<said>कितने पार्टनर्स हैं</said>", row.messages_json)  # the thread knows it was asked again
        # a different question is not a repeat; a change forgets the answers
        model = _FakeModel({"say": "789 फ्रेंचाइज़ी हैं।", "about": []})
        d = self.say("kitni franchise hain", model)
        self.assertEqual((d["reply_hi"], d.get("repeat")), ("789 फ्रेंचाइज़ी हैं।", None))
        sid = str(self.sharma.id)
        self.say("Sharma ji wali meeting ka naam GST review kar do", _FakeModel([("edit_item", {"id": sid, "title": "GST review", "said_if_done": "कर दिया।"})]))
        model = _FakeModel({"say": "आपके कुल 7,026 पार्टनर्स हैं।", "about": []})
        d = self.say("kitne partners hain", model)
        self.assertEqual((d.get("repeat"), len(model.requests)), (None, 1))

    def test_a_rename_is_done_at_once_and_the_thread_carries_it_to_the_next_turn(self):
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "title": "Test GST review"})],
                           lambda r: {"say_en": "Done: Test GST review.", "say_hi": "हो गया: Test GST review।", "about": [sid]})
        d = self.say("Sharma ji wali meeting ka naam Test GST review rakh do", model)
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.title, "Test GST review")
        self.assertEqual((d["spoken_reply"], d["booked"], d["undo"], d["engine"], d["model"]),
                         ("Done: Test GST review.", True, True, "act", "claude-sonnet-5-5"))
        first = model.requests[0]
        turn = first["messages"][0]["content"][0]["text"]
        self.assertIn(sid, turn)                                         # the open items carry their ids
        self.assertIn("<said>Sharma ji wali meeting ka naam", turn)
        self.assertTrue({"diary", "edit_item", "move_item", "give_work", "undo", "old_engine"} <= {t["name"] for t in first["tools"]})
        self.assertEqual(first["system"][0]["cache_control"], act._system_cache())  # noqa: SLF001 — an hour's entry on Claude
        self.assertEqual(BrainThread.objects.get(user=self.md).turns, 1)
        self.assertEqual(services.last_view(self.md)["items"][0]["id"], sid)  # the cursor: "isko" next means it
        # "undo": the earlier turn rides along in the thread, and the old name comes back.
        model2 = _FakeModel([("undo", {})], lambda r: {"say_en": r["t1_0"]["said"], "say_hi": "", "about": []})
        d = self.say("undo", model2)
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.title, "Meeting with Sharma ji")
        self.assertTrue(d["spoken_reply"])
        sent = model2.requests[0]["messages"]
        self.assertGreater(len(sent), 2)
        self.assertIn("Test GST review", json.dumps(sent[:-1], ensure_ascii=False))
        self.assertEqual(BrainThread.objects.get(user=self.md).turns, 2)

    def test_the_people_and_days_a_sentence_names_are_looked_up_before_the_model_reads_it(self):
        # 28 Nov 2026: "Gauri ka number" cost two model rounds (ask for the tool, then answer). The lookups the model
        # would call run first and ride with the sentence, so the answer comes in one round; the tools stay for more.
        StaffMember.objects.create(external_id="u-24", name="GAURI", department="Customer Care", designation="Executive",
                                   phone="+91 99587 25485", active=True)
        model = _FakeModel({"say_en": "Gauri ka number +91 99587 25485 hai.", "say_hi": "गौरी का नंबर +91 99587 25485 है।", "about": []})
        with mock.patch("core.ask.tp_client", return_value=object()):  # no panel: the person lookup still answers from the directory
            d = self.say("Gauri ka number kya hai", model)
        self.assertEqual((d["spoken_reply"], len(model.requests)), ("Gauri ka number +91 99587 25485 hai.", 1))
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('<evidence fetched_for="GAURI" status="complete" marks="person:GAURI=', turn)
        self.assertIn("+91 99587 25485", turn)
        self.assertLess(turn.index("<evidence"), turn.index("<said>"))
        # A day word brings that day's diary; a name that is nobody on the staff brings a search for the item.
        model2 = _FakeModel({"say_en": "Kal 10:30 baje Sharma ji ke saath.", "say_hi": "", "about": [str(self.sharma.id)]})
        self.say("kal meri pehli meeting kaunsi hai, Sharma ji wali hi na", model2)
        turn = model2.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('fetched_for="kal, sharma"', turn)
        self.assertIn("Meeting with Sharma ji", turn)
        self.assertEqual(len(model2.requests), 1)

    def test_a_plain_question_goes_to_the_everyday_model_and_a_change_to_the_strong_one(self):
        # 1 Dec 2026, his go: Sol for read-only questions, Astra kept for actions; a doubt goes the strong way.
        with override_settings(JARVIS_AI_ACT_READ_MODEL="claude-haiku-5-5"):
            model = _FakeModel({"say": "Do.", "about": []})
            d = self.say("kal kitni meetings hain", model)
            self.assertEqual((d["model"], model.requests[0]["model"]), ("claude-haiku-5-5", "claude-haiku-5-5"))
            self.assertIn('{"escalate": true}', model.requests[0]["system"][0]["text"])  # unsure, it hands the turn to the strong model
            for said in ("Sharma ji wali meeting 11 baje kar do", "kal 4 baje Sharma ji ke saath meeting", "Nikki ko bolo kal kitne kaam hain", "haan"):
                model = _FakeModel({"say": "Ji.", "about": []})
                self.say(said, model)
                self.assertEqual(model.requests[0]["model"], "claude-sonnet-5-5", said)
        for said, want in (("Nikki ke paas kitne kaam hain", True), ("aaj kya hai?", True), ("आकाश का नंबर क्या है", True), ("Sharma ji wali kab hai", True),
                           ("main kab free hoon", True), ("what do I have today", True), ("mere staff mein kitne log hain", True),
                           ("Sharma ji wali 4 baje kar do", False), ("kal 4 baje meeting", False), ("Nikki ko bolo kitne kaam hain", False),
                           ("nahi", False), ("Mehta ji ka number 98765 43210 hai", False), ("मेहता जी वाली हटा दो", False), ("", False)):
            self.assertEqual(act.reads_only(said), want, said)

    def test_a_question_gets_one_lookup_round_and_then_answers_from_what_it_has(self):
        model = _FakeModel([("diary", {"day": "today"})], lambda r: {"say": "Aaj do meetings hain.", "about": []})
        d = self.say("aaj kitni meetings hain", model)
        self.assertEqual((d["spoken_reply"], len(model.requests)), ("Aaj do meetings hain.", 2))
        self.assertEqual(model.requests[1]["tool_choice"], {"type": "none"})            # the second round answers, no more lookups
        self.assertIn("No more lookups this turn", json.dumps(model.requests[1]["messages"][-1], ensure_ascii=False))
        # A change keeps its rounds.
        sid = str(self.sharma.id)
        model = _FakeModel([("diary", {"day": "tomorrow"})], [("move_item", {"id": sid, "time": "11:00"})], lambda r: {"say": "Done.", "about": [sid]})
        d = self.say("Sharma ji wali meeting ko kal 11 baje kar do", model)
        self.assertEqual((d["spoken_reply"], len(model.requests)), ("Done.", 3))
        self.assertNotIn("tool_choice", model.requests[1])

    def test_a_sentence_the_phone_takes_back_stops_before_its_tools_run(self):
        # 1 Dec 2026: he went on talking after the pause that sent the sentence; the relay withdraws it (the phone posts
        # /live/cancel/) and sends the whole sentence as the next turn.
        sid = str(self.sharma.id)

        def thinking(_results):
            r = self.md_client.post("/api/v1/assistant/live/cancel/", {}, format="json")  # lands while the model is still thinking
            self.assertEqual((r.status_code, r.json()["stopped"]), (200, True))
            return [("edit_item", {"id": sid, "title": "Half a sentence"})]

        model = _FakeModel(thinking, {"say": "Done.", "about": [sid]})
        d = self.say("Sharma ji wali meeting ka naam", model)
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.title, "Meeting with Sharma ji")                      # nothing was changed
        self.assertEqual((d["silent"], d["cancelled"], d["spoken_reply"], len(model.requests)), (True, True, "", 1))
        self.assertFalse(BrainThread.objects.filter(user=self.md, turns__gt=0).exists())  # and no trace in the thread
        # The whole sentence follows as a turn of its own (never the withdrawn one's answer, though it starts the same).
        model2 = _FakeModel([("edit_item", {"id": sid, "title": "Budget review", "said_if_done": "Done: Budget review."})])
        d = self.say("Sharma ji wali meeting ka naam Budget review rakh do", model2)
        self.sharma.refresh_from_db()
        self.assertEqual((self.sharma.title, d["spoken_reply"], d.get("cancelled")), ("Budget review", "Done: Budget review.", None))
        # A cancel after a change was made is refused: the change stands and its line is said.
        def late(_results):
            act.cancel(self.md)
            return {"say": "Renamed to GST.", "about": [sid]}

        model3 = _FakeModel([("edit_item", {"id": sid, "title": "GST"})], late)
        d = self.say("isko GST naam do", model3)
        self.sharma.refresh_from_db()
        self.assertEqual((self.sharma.title, d["spoken_reply"]), ("GST", "Renamed to GST."))

    def test_a_saved_contacts_number_rides_with_the_sentence(self):
        # 1 Dec 2026: "Aakash ka number" (a saved contact, named in Devanagari by the transcript) found nothing on live.
        services.add_contact(self.md, "Aakash", "designer", "70561 23456")
        model = _FakeModel({"say": "आकाश का नंबर +91 70561 23456 है।", "about": []})
        d = self.say("आकाश का नंबर क्या है", model)
        self.assertEqual((d["speak_text"], len(model.requests)), ("आकाश का नंबर +91 70561 23456 है।", 1))
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('fetched_for="Aakash"', turn)
        self.assertIn("+91 70561 23456", turn)
        # Nothing named: nothing fetched, nothing added.
        model3 = _FakeModel({"say_en": "Ji.", "say_hi": "जी।", "about": []})
        self.say("theek hai", model3)
        self.assertNotIn("<evidence", model3.requests[0]["messages"][-1]["content"][0]["text"])

    def test_lookups_warmed_while_he_spoke_are_not_run_again(self):
        from core import evidence  # noqa: PLC0415

        done = evidence.warm(self.md, "kal meri pehli", True)
        self.assertIn("diary:kal", done["keys"])
        model = _FakeModel({"say_en": "Kal 10:30 baje Sharma ji ke saath.", "say_hi": "", "about": [str(self.sharma.id)]})
        with mock.patch("core.evidence.run_jobs", wraps=evidence.run_jobs) as jobs_run:
            d = self.say("kal meri pehli meeting kaunsi hai", model)
        self.assertEqual(d["spoken_reply"], "Kal 10:30 baje Sharma ji ke saath.")
        asked_for = [job[0] for call in jobs_run.call_args_list for job in call.args[0]]
        self.assertNotIn("diary:kal", asked_for)  # taken from the warm-up, not fetched again
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn("Meeting with Sharma ji", turn)  # and the model still got the day
        self.assertIsNone(evidence.take_warm(self.md, True))  # consumed by that turn
        # a turn that writes drops whatever was warmed meanwhile
        evidence.warm(self.md, "kal", True)
        writer = _FakeModel([("move_item", {"id": str(self.sharma.id), "time": "11:00", "said_if_done": "Sharma ji 11 baje pe."})],
                            {"say_en": "Moved to 11.", "say_hi": "", "about": [str(self.sharma.id)]})
        self.say("Sharma ji wali 11 baje kar do", writer)
        self.assertIsNone(evidence.take_warm(self.md, True))

    def test_a_lookup_that_misses_its_deadline_is_marked_incomplete_not_empty(self):
        import time as clock  # noqa: PLC0415
        from core import evidence  # noqa: PLC0415

        def slow():
            clock.sleep(0.4)
            return {"never": "seen"}

        work = [("person:Ankur Sir", "Ankur Sir", slow, True), ("diary:kal", "kal", (lambda: {"items": []}), False)]
        with mock.patch("core.evidence.PANEL_SECONDS", 0.1), mock.patch("core.evidence.LOCAL_SECONDS", 0.05):
            results, fetched, late = evidence.run_jobs(work, threads=True)
        self.assertEqual((fetched, late, results), (["kal"], ["Ankur Sir"], {"diary:kal": {"items": []}}))
        # In line (the test runner's way) everything is fetched, and a failing lookup is a fact, not the turn's end.
        results, fetched, late = evidence.run_jobs([("staff", "staff", (lambda: 1 / 0), False)], threads=False)
        self.assertEqual((fetched, late), (["staff"], []))
        self.assertIn("ZeroDivisionError", results["staff"]["error"])

    def test_the_same_utterance_id_again_is_the_same_turn_whatever_the_words(self):
        # The line gives each committed sentence one id (28 Nov 2026); the server reads it again as the same turn,
        # even when the voice model wrote the words differently the second time.
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "title": "GST review"})], lambda r: {"say_en": "Done: GST review.", "say_hi": "", "about": [sid]})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model):
            d1 = act.run(self.md, "Sharma ji wali meeting ka naam GST review rakh do", utterance="item_abc")
            with mock.patch("core.act.SAME_TURN_SECONDS", -1):  # the words alone would not make it a repeat
                d2 = act.run(self.md, "Sharma ji wali meeting ka naam GST review rakh do please", utterance="item_abc")
                d3 = act.run(self.md, "Sharma ji wali meeting ka naam GST review rakh do please", utterance="item_xyz")
        self.assertEqual((d1["spoken_reply"], d1.get("duplicate")), ("Done: GST review.", None))
        self.assertEqual((d2["spoken_reply"], d2["duplicate"]), ("Done: GST review.", True))
        self.assertIsNotNone(d3)
        self.assertIsNone(d3.get("duplicate"))

    def test_a_filler_gets_silence_and_stays_in_the_thread(self):
        # His test, 28 Nov 2026: "okay" got "Boliye.", "hello" got "Sun raha hoon." between his real sentences.
        model = _FakeModel({"silent": True})
        d = self.say("okay", model)
        self.assertEqual((d["silent"], d["spoken_reply"], d["speak_text"], d["view"], d["action"]), (True, "", "", None, "answer"))
        self.assertEqual(BrainThread.objects.get(user=self.md).turns, 1)  # the words stay: the next sentence is read with them
        self.assertIn('{"silent": true}', model.requests[0]["system"][0]["text"])
        model2 = _FakeModel({"say_en": "30 minute ki hai.", "say_hi": "30 मिनट की है।", "about": [str(self.sharma.id)]})
        self.say("kitni der ki hai meeting", model2)
        self.assertIn("okay", json.dumps(model2.requests[0]["messages"][:-1], ensure_ascii=False))

    def test_a_sure_change_given_with_its_line_ends_in_one_round(self):
        # 28 Nov 2026: a change cost two rounds (the tool, then the line). Given with said_if_done and reported done,
        # the line is said and the turn ends; a clash or a failure still comes back to the model.
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "minutes": 40, "said_if_done": "Sharma ji wali meeting 40 minute ki kar di.",
                                            "said_if_done_hi": "शर्मा जी वाली मीटिंग 40 मिनट की कर दी।"})])
        d = self.say("kal Sharma ji wali meeting 40 minute ki kar do", model)
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.estimated_minutes, 40)
        self.assertEqual((d["spoken_reply"], d["reply_hi"], d["booked"], len(model.requests)),
                         ("Sharma ji wali meeting 40 minute ki kar di.", "शर्मा जी वाली मीटिंग 40 मिनट की कर दी।", True, 1))
        self.assertEqual(services.last_view(self.md)["items"][0]["id"], sid)
        self.assertEqual(BrainThread.objects.get(user=self.md).turns, 1)
        # The tool never sees the line; the args it gets are its own.
        self.assertNotIn("said_if_done", json.dumps(model.requests[0]["messages"], ensure_ascii=False))
        # A clash: the line is held back and the model reads the fact as before.
        mid = str(self.mehta.id)
        model2 = _FakeModel([("move_item", {"id": mid, "time": "10:30", "said_if_done": "Mehta ji 10:30 pe."})],
                            lambda r: {"say_en": "Sharma ji 10:30 pe hain; Mehta ji ko 11 rakh dun?", "say_hi": "", "about": [mid]})
        d = self.say("Mehta ji wali 10:30 kar do", model2)
        self.assertEqual((d["spoken_reply"], len(model2.requests)), ("Sharma ji 10:30 pe hain; Mehta ji ko 11 rakh dun?", 2))

    def test_a_named_screen_action_or_the_briefing_goes_to_the_fixed_engine_without_a_second_reading(self):
        # 28 Nov 2026: "Open settings" cost 7 s because the hand-off made the old reader re-read the sentence.
        model = _FakeModel([("old_engine", {"screen": "open_settings"})])
        d = self.say("settings kholo", model)  # the fixed engine must not ask the model: say() asserts that
        self.assertEqual((d["action"], d["screen_action"], d["engine"]), ("screen", "open_settings", "act"))
        self.assertTrue(d["spoken_reply"])
        model2 = _FakeModel([("old_engine", {"briefing": True})])
        d = self.say("aaj ka briefing do", model2)
        self.assertEqual(d["action"], "briefing")
        model3 = _FakeModel([("old_engine", {"end": True})])
        d = self.say("bas, thank you", model3)
        self.assertEqual(d["action"], "end")

    def test_a_sentence_committed_in_two_pieces_is_one_turn_and_a_repeated_line_is_counted(self):
        # The second piece arrives as the whole sentence with a word more (the voice model wrote it again): one turn.
        model = _FakeModel({"say_en": "Here's your staff list.", "say_hi": "यह रही आपकी स्टाफ़ लिस्ट।", "about": [], "show": "people"})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model):
            d1 = act.run(self.md, "show me my staff list", utterance="item_1")
            d2 = act.run(self.md, "show me my staff list please", utterance="item_2")
            d3 = act.run(self.md, "staff list", utterance="item_3")  # too short to stand for the whole sentence
        self.assertEqual((d1.get("duplicate"), d2["duplicate"]), (None, True))
        self.assertEqual((d3.get("duplicate"), len(model.requests), d3["spoken_reply"]), (None, 2, "Ji."))  # the fake's default line
        # The same line as the last turn again is a warning in the log (measured, then fixed at its cause).
        model2 = _FakeModel({"say_en": "Ji.", "say_hi": "जी।", "about": []})
        with self.assertLogs("jarvis.act", level="WARNING") as logs, mock.patch("core.act.SAME_TURN_SECONDS", -1):
            self.say("staff list dikhao", model2)
        self.assertTrue(any("same line as the last turn" in line for line in logs.output), logs.output)

    def test_a_force_the_speaker_never_said_does_not_skip_the_clash_check(self):
        # 10 Dec 2026, the local model: "Aakash ke saath kal 10 baje meeting" was booked on top of Mansi's 10 o'clock.
        mid = str(self.mehta.id)
        day = tu.to_local(self.mehta.due_at).date().isoformat()
        at = tu.to_local(self.mehta.due_at).strftime("%H:%M")
        model = _FakeModel([("create_item", {"title": "Meeting with Aakash", "kind": "MEETING", "date": day, "time": at, "force": True})],
                           lambda r: {"say_en": "Mehta ji is at that time.", "say_hi": "", "about": [mid]})
        before = PrivateTask.objects.filter(owner=self.md).count()
        d = self.say(f"Aakash ke saath meeting rakh do {at} baje", model)
        self.assertEqual(PrivateTask.objects.filter(owner=self.md).count(), before, d["spoken_reply"])  # nothing booked on top
        self.assertIn("clash", json.dumps(model.requests[-1]["messages"][-1], ensure_ascii=False))
        # Said in his own words, the slot is taken anyway.
        model = _FakeModel([("create_item", {"title": "Meeting with Aakash", "kind": "MEETING", "date": day, "time": at, "force": True,
                                             "said_if_done": "Rakh di."})])
        self.say(f"Aakash ke saath {at} baje meeting rakh do, wahin rakho phir bhi", model)
        self.assertEqual(PrivateTask.objects.filter(owner=self.md).count(), before + 1)

    def test_a_clash_question_is_kept_on_the_server_and_haan_runs_the_plan_it_offered(self):
        # 28 Nov 2026: the clash's plan lives in a PendingAsk row, so "haan" applies exactly what was offered, after a
        # reconnect or a thread restart too, and never the same question twice.
        from core.models import BrainRefs, PendingAsk  # noqa: PLC0415
        sid, mid = str(self.sharma.id), str(self.mehta.id)
        model = _FakeModel([("move_item", {"id": sid, "time": "16:00"})],
                           lambda r: {"say_en": f"4 baje Mehta ji hain. Sharma ji ko {r['t1_0']['suggested']['time']} rakh dun?", "say_hi": "", "about": [sid]})
        d = self.say("Sharma ji wali meeting 4 baje kar do", model)
        self.assertIn("rakh dun?", d["spoken_reply"])
        row = PendingAsk.objects.get(user=self.md, status="open")
        self.assertEqual((row.kind, row.plan["tool"], row.plan["target"], row.plan["blockers"]), ("clash", "move_item", sid, [mid]))
        self.assertEqual(row.plan["args"]["time"], "16:00")
        self.assertTrue(row.plan["suggested"]["time"] > "16:00")
        state = BrainRefs.objects.get(user=self.md)
        self.assertEqual((state.focus["id"], state.secondary["id"]), (sid, mid))
        # The next turn (after the day's thread was wiped, as a restart or a reconnect would) still sees the question.
        BrainThread.objects.filter(user=self.md).update(messages_json="[]")
        model2 = _FakeModel([("answer_asked", {"decision": "yes", "option": "suggested"})],
                            lambda r: {"say_en": f"Done: Sharma ji {r['t1_0']['when']}.", "say_hi": "", "about": [sid]})
        d = self.say("haan", model2)
        turn = model2.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('<asked kind="clash">', turn)
        self.assertIn(f"[{mid}]", turn)
        self.assertIn('<refs focus="[' + sid, turn)
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).strftime("%H:%M"), row.plan["suggested"]["time"])
        row.refresh_from_db()
        self.assertEqual(row.status, "answered")
        self.assertTrue(d["booked"])

    def test_a_plan_whose_items_moved_meanwhile_is_not_applied(self):
        from core.models import PendingAsk  # noqa: PLC0415
        sid, mid = str(self.sharma.id), str(self.mehta.id)
        model = _FakeModel([("move_item", {"id": sid, "time": "16:00"})], lambda r: {"say_en": "Mehta ji 4 baje hain; 4:30 rakh dun?", "say_hi": "", "about": [sid]})
        self.say("Sharma ji wali meeting 4 baje kar do", model)
        # Meanwhile Mehta ji's meeting was moved by hand: the stored plan no longer matches the diary.
        services.update_private_task(self.md, mid, {"due_time": time(17, 0)}, self.mehta.version)
        model2 = _FakeModel([("answer_asked", {"decision": "yes", "option": "suggested"})],
                            lambda r: {"say_en": "Mehta ji ab 5 baje hain; Sharma ji 4 baje rakh dun?", "say_hi": "", "about": [sid]})
        d = self.say("haan", model2)
        last = model2.requests[1]["messages"][-1]["content"][0]["content"]
        self.assertIn('"changed": true', last)
        self.assertEqual(PendingAsk.objects.get(user=self.md).status, "superseded")
        self.assertFalse(d["booked"])
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).strftime("%H:%M"), "10:30")  # untouched

    def test_an_expired_question_is_read_as_expired_and_a_late_haan_does_nothing(self):
        from core.models import PendingAsk  # noqa: PLC0415
        sid = str(self.sharma.id)
        model = _FakeModel([("move_item", {"id": sid, "time": "16:00"})], lambda r: {"say_en": "4:30 rakh dun?", "say_hi": "", "about": [sid]})
        self.say("Sharma ji wali meeting 4 baje kar do", model)
        PendingAsk.objects.filter(user=self.md).update(expires_at=tu.now_local() - timedelta(minutes=1))
        model2 = _FakeModel([("answer_asked", {"decision": "yes", "option": "suggested"})],
                            lambda r: {"say_en": "Sharma ji ko 4:30 kar dun?", "say_hi": "", "about": [sid]})
        self.say("haan", model2)
        turn = model2.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('<asked status="expired" kind="clash">', turn)
        self.assertIn("ran out", model2.requests[1]["messages"][-1]["content"][0]["content"])
        self.assertEqual(PendingAsk.objects.get(user=self.md).status, "expired")
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).strftime("%H:%M"), "10:30")

    def test_a_which_one_the_model_asked_is_kept_and_pehli_runs_the_stored_instruction(self):
        from core.models import PendingAsk  # noqa: PLC0415
        sid, mid = str(self.sharma.id), str(self.mehta.id)
        model = _FakeModel({"say_en": "Do meetings hain: Sharma ji 10:30 ya Mehta ji 4 baje?", "say_hi": "", "about": [sid, mid],
                            "ask": {"kind": "which_one", "ids": [sid, mid], "then": {"tool": "cancel_items", "args": {}}}})
        d = self.say("kal wali meeting cancel kar do", model)
        row = PendingAsk.objects.get(user=self.md, status="open")
        self.assertEqual((row.kind, [o["id"] for o in row.options], row.plan["then"]["tool"]), ("which_one", [sid, mid], "cancel_items"))
        BrainThread.objects.filter(user=self.md).update(messages_json="[]")  # a restart loses nothing
        model2 = _FakeModel([("answer_asked", {"decision": "yes", "which": [sid]})],
                            lambda r: {"say_en": "Sharma ji wali cancel kar di.", "say_hi": "", "about": [sid]})
        d = self.say("pehli wali", model2)
        self.assertIn('<asked kind="which_one">', model2.requests[0]["messages"][-1]["content"][0]["text"])
        self.sharma.refresh_from_db()
        self.mehta.refresh_from_db()
        self.assertEqual((self.sharma.status, self.mehta.status), (Status.CANCELLED, Status.OPEN))
        self.assertEqual(PendingAsk.objects.get(user=self.md).status, "answered")
        self.assertTrue(d["booked"])

    def test_a_change_on_an_item_that_moved_since_the_model_saw_it_is_refused_with_the_fresh_item(self):
        # 28 Nov 2026: the model acts on the picture it was given. An item it never saw in this thread (beyond the
        # listed ones, an id out of old text) or one that moved since is refused with the item as it is now, and the
        # change goes through once the model has looked at it.
        mid = str(self.mehta.id)
        with mock.patch("core.act.OPEN_ITEMS_PER_LIST", 1):  # only Sharma ji's 10:30 is listed; Mehta ji's 4 PM is "+1 more"
            model = _FakeModel({"say_en": "Ji.", "say_hi": "", "about": []})
            self.say("theek hai", model)
            self.assertNotIn(mid, model.requests[0]["messages"][0]["content"][0]["text"])
            # The sentence names nobody, so no evidence shows the item either: the model acts on an id it never saw.
            model2 = _FakeModel([("move_item", {"id": mid, "time": "15:00"})], [("item", {"id": mid})], [("move_item", {"id": mid, "time": "15:00"})],
                                lambda r: {"say_en": "Done: Mehta ji 3 baje.", "say_hi": "", "about": [mid]})
            d = self.say("us wali ko 3 baje kar do", model2)
        first = model2.requests[1]["messages"][-1]["content"][0]["content"]
        self.assertIn('"changed": true', first)
        self.assertIn("not seen it", first)
        self.mehta.refresh_from_db()
        self.assertEqual((tu.to_local(self.mehta.due_at).strftime("%H:%M"), d["spoken_reply"], len(model2.requests)), ("15:00", "Done: Mehta ji 3 baje.", 4))
        # Seen now: a change by hand after this turn is caught by its version next time (no listing refreshes it).
        services.update_private_task(self.md, mid, {"notes": "moved by hand"}, PrivateTask.objects.get(id=mid).version)
        with mock.patch("core.act.OPEN_ITEMS_PER_LIST", 1):
            model3 = _FakeModel([("edit_item", {"id": mid, "title": "Site visit"})], lambda r: {"say_en": r["t1_0"].get("note", "")[:40], "say_hi": "", "about": [mid]})
            self.say("isko site visit naam do", model3)
        self.assertIn('"changed": true', model3.requests[1]["messages"][-1]["content"][0]["content"])
        self.mehta.refresh_from_db()
        self.assertEqual(self.mehta.title, "Meeting with Mehta ji")

    def test_kal_is_resolved_by_the_tense_and_the_reply_must_name_the_day(self):
        # 28 Nov 2026: "kal ki meeting kaisi rahi" is yesterday, "kal ki meeting kab hai" tomorrow; the date rides with the
        # sentence, the diary for that date is fetched, and a line that does not name the day is counted.
        from core.models import BrainRefs  # noqa: PLC0415
        today = tu.today_local()
        yesterday, tomorrow = (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat()
        # (40, never 3: on the 4th of a month "3" is yesterday's date number and the line would count as naming the day)
        model = _FakeModel({"say_en": "Kal 40 meetings hui thi.", "say_hi": "", "about": []})
        with self.assertLogs("jarvis.act", level="WARNING") as logs:
            self.say("kal ki meetings kaisi rahi", model)
        turn = model.requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn(f'<day word="kal" date="{yesterday}"', turn)
        self.assertIn('direction="past" basis="tense:past" say_date="true"/>', turn)
        self.assertIn(f'"day": "{yesterday}"', turn)  # the diary fetched for that day, not for tomorrow
        self.assertTrue(any("did not name the day" in line for line in logs.output), logs.output)
        self.assertEqual(BrainRefs.objects.get(user=self.md).last_day["direction"], "past")
        model2 = _FakeModel({"say_en": f"Kal, {today + timedelta(days=1):%A} ko koi meeting nahi hai.", "say_hi": "", "about": []})
        self.say("kal ki pehli meeting kab hai", model2)
        turn = model2.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn(f'<day word="kal" date="{tomorrow}" weekday="{today + timedelta(days=1):%A}" direction="future" basis="tense:future"', turn)
        # A short follow-up keeps the last direction; "aur parso?" after a question about tomorrow is the day after.
        model3 = _FakeModel({"say_en": "Parso bhi kuch nahi.", "say_hi": "", "about": []})
        self.say("aur parso?", model3)
        self.assertIn(f'<day word="parso" date="{(today + timedelta(days=2)).isoformat()}" weekday=', model3.requests[0]["messages"][-1]["content"][0]["text"])

    def test_the_model_reads_a_window_of_the_day_and_the_rest_as_a_recap(self):
        # 28 Nov 2026: by evening the whole day (40k tokens) rode along on every call and cost two seconds a round.
        # The model now reads the last turns; the earlier ones are folded into a recap, and the day is kept whole.
        for n in range(act.WINDOW_TURNS + 1):
            with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=_FakeModel({"say": f"जी, {n}।"})):
                act.run(self.md, f"theek hai number {n}")
        row = BrainThread.objects.get(user=self.md)
        self.assertEqual((row.turns, row.anchor), (act.WINDOW_TURNS + 1, 0))  # the window moves when the NEXT turn loads
        model = _FakeModel({"say": "जी।"})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model):
            act.run(self.md, "aur ek baat")
        row.refresh_from_db()
        sent = model.requests[0]["messages"]
        self.assertGreater(row.anchor, 0)
        self.assertLessEqual(sum(1 for m in sent if m["role"] == "user" and "<said>" in json.dumps(m)), act.KEEP_TURNS + 1)
        self.assertIn("<earlier_today>", sent[0]["content"][0]["text"])        # the recap rides once, ahead of the window
        self.assertIn("Speaker: theek hai number 0", sent[0]["content"][0]["text"])
        self.assertNotIn("<earlier_today>", sent[-1]["content"][0]["text"])    # not again in the turn itself
        self.assertIn("JARVIS: जी, 0।", row.recap)
        self.assertEqual(len([m for m in json.loads(row.messages_json) if m["role"] == "user" and "<said>" in json.dumps(m)]), act.WINDOW_TURNS + 2)  # the day is whole
        # The window stays put for the next turns (the cached prefix holds), until it has grown past the limit again.
        anchor = row.anchor
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=_FakeModel({"say": "जी।"})):
            act.run(self.md, "theek hai phir")
        row.refresh_from_db()
        self.assertEqual(row.anchor, anchor)

    def test_one_say_in_the_speakers_script_is_spoken_and_shown_as_it_is(self):
        d = self.say("Gauri ka number kya hai", _FakeModel({"say": "गौरी का नंबर 9958725485 है।", "about": []}))
        self.assertEqual((d["speak_lang"], d["speak_text"], d["spoken_reply"], d["reply_hi"]),
                         ("hi", "गौरी का नंबर 9958725485 है।", "गौरी का नंबर 9958725485 है।", "गौरी का नंबर 9958725485 है।"))
        d = self.say("what is Gauri's number", _FakeModel({"say": "Gauri's number is 9958725485.", "about": []}))
        self.assertEqual((d["speak_lang"], d["speak_text"], d["reply_hi"]), ("en", "Gauri's number is 9958725485.", ""))
        # A sure change with one Devanagari line is spoken as Hindi too.
        sid = str(self.sharma.id)
        d = self.say("Sharma ji wali 40 minute ki kar do", _FakeModel([("edit_item", {"id": sid, "minutes": 40, "said_if_done": "शर्मा जी वाली मीटिंग 40 मिनट की कर दी।"})]))
        self.assertEqual((d["speak_lang"], d["speak_text"]), ("hi", "शर्मा जी वाली मीटिंग 40 मिनट की कर दी।"))

    def test_a_refusing_panel_is_left_alone_for_a_while(self):
        # 28 Nov 2026: every staff question waited 1.3 s for the panel to refuse the laptop's address, every time.
        from core.taskpanel import sync as tp_sync  # noqa: PLC0415
        from core.taskpanel.client import TaskPanelError  # noqa: PLC0415
        tp_sync._last_directory_sync["at"] = None  # noqa: SLF001
        tp_sync._last_directory_sync.pop("failed_at", None)  # noqa: SLF001
        refused = mock.Mock()
        refused.directory.side_effect = TaskPanelError(403, "ip_not_allowed", "This address is not allowed")
        with mock.patch("core.taskpanel.sync.get_client", return_value=refused):
            with self.assertRaises(TaskPanelError):
                tp_sync.sync_directory(self.md, force=True)
            self.assertTrue(tp_sync.panel_down())
            self.assertEqual(tp_sync.sync_directory(self.md), 0)   # not asked again while it is down
        self.assertEqual(refused.directory.call_count, 1)
        tp_sync._last_directory_sync.pop("failed_at", None)  # noqa: SLF001
        self.assertFalse(tp_sync.panel_down())

    def test_devanagari_names_and_staff_words_are_matched_for_the_prefetch(self):
        from core import evidence  # noqa: PLC0415
        self.assertEqual([evidence.latin(w) for w in ("गौरी", "निक्की", "अंकुर", "हिमांशु", "शर्मा", "Gauri")],
                         ["gauri", "nikki", "ankur", "himanshu", "sharma", "gauri"])
        # The rough Latin ("manasi", "mehata") still finds the name: the match allows for the dropped vowel.
        self.assertTrue(all(evidence._same_name(w, p) for w, p in (("मानसी", "Mansi"), ("मेहता", "Mehta"), ("गौरी", "GAURI"), ("niki", "NIKKI"))))  # noqa: SLF001
        self.assertFalse(evidence._same_name("मानसी", "Mehta"))  # noqa: SLF001
        StaffMember.objects.create(external_id="u-24", name="GAURI", department="Customer Care", designation="Executive", active=True)
        model = _FakeModel({"say": "गौरी का नंबर नहीं लिखा है।", "about": []})
        with mock.patch("core.ask.tp_client", return_value=object()):
            self.say("गौरी का नंबर क्या है", model)
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('fetched_for="GAURI"', turn)
        model2 = _FakeModel({"say": "ये रही।", "show": "people", "about": []})
        self.say("मेरे स्टाफ की लिस्ट दिखाओ", model2)
        self.assertIn('fetched_for="staff"', model2.requests[0]["messages"][-1]["content"][0]["text"])
        model3 = _FakeModel({"say": "कल 10:30 बजे।", "about": [str(self.sharma.id)]})
        self.say("शर्मा जी वाली मीटिंग कब है", model3)
        turn = model3.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('fetched_for="sharma"', turn)
        self.assertIn("Meeting with Sharma ji", turn)

    def test_a_team_member_and_a_staff_member_are_found_in_either_script_and_spelling(self):
        # 10 Dec 2026 (the architecture note's "Mansi / Maansi / Mansee / मानसी"): the team and the panel's staff by sound.
        from core import evidence  # noqa: PLC0415
        self.assertEqual([evidence.latin(w) for w in ("मानसी", "कमलेश", "अनमोल", "मनोज", "रमेश", "गौरव")],
                         ["mansi", "kamlesh", "anmol", "manoj", "ramesh", "gaurav"])
        mansi = User.objects.get(username="manager")  # the manager, Mansi (migration 0017)
        for said in ("मानसी", "Maansi", "Mansee", "mansi ji", "मानसी जी"):
            found = services.find_people(said)
            self.assertEqual((found["status"] in ("known", "close"), found["people"]), (True, [mansi]), said)
        self.assertEqual(services.find_people("Manish")["people"], [])  # another name is never taken
        StaffMember.objects.create(external_id="u-31", name="KAMLESH YADAV", department="Accounts", designation="Executive", active=True)
        self.assertEqual([s.name for s in services.resolve_staff("कमलेश")[0]], ["KAMLESH YADAV"])

    def test_a_name_heard_differently_still_meets_its_items_and_people(self):
        from core import evidence  # noqa: PLC0415
        # Speech recognition wrote Mehta as "मैता" (his test, 29 Nov 2026): the sound of a name is compared, not its letters.
        self.assertEqual(evidence.sounds("मैता"), evidence.sounds("Mehta"))
        self.assertTrue(all(evidence._same_name(w, p) for w, p in (("मैता", "Mehta"), ("Laxmi", "Lakshmi"), ("Gourav", "Gaurav"), ("Pria", "Priya"))))  # noqa: SLF001
        self.assertFalse(evidence._same_name("Sunil", "Sunita"))  # noqa: SLF001
        model = _FakeModel({"say": "कल 4 बजे।", "about": [str(self.mehta.id)]})
        self.say("मैता जी वाली मीटिंग कब है", model)
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('fetched_for="maita"', turn)
        self.assertIn("Meeting with Mehta ji", turn.split("<evidence")[1])

    def test_a_lookup_already_in_the_thread_is_named_unchanged_instead_of_sent_again(self):
        today = tu.today_local()
        services.create_private_task(self.md, {"title": "Pay the Pune vendor", "kind": Kind.TASK, "priority": Priority.NORMAL, "due_date": today})
        model = _FakeModel({"say": "एक काम है: Pune vendor की payment।", "about": []})
        self.say("आज क्या क्या है", model)
        first = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn("Pay the Pune vendor", first.split("<evidence")[1])
        # The same day asked about again (29 Nov 2026: "aaj" in nearly every sentence put the whole day's list into
        # the thread each time, 7,500 characters a turn): named as unchanged, not sent again.
        model2 = _FakeModel({"say": "वही एक काम।", "about": []})
        self.say("आज और क्या है", model2)
        block = model2.requests[0]["messages"][-1]["content"][0]["text"].split("<evidence")[1]
        self.assertIn('unchanged="diary:आज', block)
        self.assertNotIn("Pay the Pune vendor", block)
        # Something changed on the day: the list goes in full again.
        services.create_private_task(self.md, {"title": "Call the bank", "kind": Kind.TASK, "priority": Priority.NORMAL, "due_date": today})
        model3 = _FakeModel({"say": "दो काम हैं।", "about": []})
        self.say("आज kitne kaam hain", model3)
        block3 = model3.requests[0]["messages"][-1]["content"][0]["text"].split("<evidence")[1]
        self.assertNotIn("unchanged=", block3)
        self.assertIn("Call the bank", block3)

    def test_a_plain_answer_in_the_closed_app_conversation_is_an_answer_not_a_cancel(self):
        # 29 Nov 2026 (seen in the bank's transcripts): every brain answer through /assistant/turn/ came back as
        # "cancel_pending" (the brain's card_done flag was read as a dropped card when no card was waiting), and the
        # closed-app loop then kept the microphone waiting as if a question were open.
        model = _FakeModel({"say": "कल 10:30 बजे।", "about": [str(self.sharma.id)]})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", mock.Mock(side_effect=AssertionError("the fixed engine must not read this"))):
            r = self.md_client.post("/api/v1/assistant/turn/", {"text": "Sharma ji wali meeting kab hai"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["action"], r.json()["show"]), ("answer", "कल 10:30 बजे।"))

    def test_a_surname_alone_marks_the_staff_match_and_waiting_words_fetch_the_alerts(self):
        from core import evidence  # noqa: PLC0415
        # "Gupta ji ke saath meeting" meets staff member Neha Gupta only through her surname (the bank, 29 Nov 2026: the
        # brain set a staff meeting with her instead of his own meeting with an outside Gupta ji): the match is marked.
        self.assertTrue(evidence._by_surname_only("kal 2 baje Gupta ji ke saath meeting rakho", "Neha Gupta"))  # noqa: SLF001
        self.assertFalse(evidence._by_surname_only("Neha Gupta ko bolo", "Neha Gupta"))  # noqa: SLF001
        self.assertFalse(evidence._by_surname_only("Nikki ko bolo", "Nikki"))  # noqa: SLF001
        model = _FakeModel({"say": "कल 2 बजे गुप्ता जी के साथ मीटिंग रख दी।", "about": []})
        with mock.patch("core.ask.tp_client", return_value=object()):
            self.say("kal 2 baje Gupta ji ke saath meeting rakho", model)  # Neha Gupta is on the mock panel's staff
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('"matched_on": "surname only', turn)
        self.assertIn("surname with ji", model.requests[0]["system"][0]["text"])
        # Alerts and updates are fetched before the model reads the sentence (his four alert questions of 29 Nov 2026
        # each took a tool round for the waiting list).
        model2 = _FakeModel({"say": "कोई अपडेट नहीं।", "about": []})
        self.say("mere liye koi update aaya?", model2)
        self.assertIn('fetched_for="waiting"', model2.requests[0]["messages"][-1]["content"][0]["text"])
        # A post instead of a name ("डायरेक्टर का नाम क्या है", his turn of 29 Nov 2026: a search round) brings the staff list;
        # an English word written in Devanagari ("डेवलपर" for QTC Developer2) meets the name by its consonants.
        self.assertTrue(evidence._same_name("डेवलपर", "Developer2"))  # noqa: SLF001
        self.assertFalse(evidence._same_name("डेवलपर", "Deepak"))  # noqa: SLF001
        model3 = _FakeModel({"say": "डायरेक्टर आशा हैं।", "about": []})
        with mock.patch("core.ask.tp_client", return_value=object()):
            self.say("डायरेक्टर का नाम क्या है", model3)
        self.assertIn('fetched_for="staff"', model3.requests[0]["messages"][-1]["content"][0]["text"])

    def test_undo_ends_in_one_round_with_the_engines_own_line(self):
        # The bank, 29 Nov 2026: "nahi nahi, undo karo" took two rounds (10.7 s) only to repeat what the engine had said.
        model = _FakeModel([("complete_item", {"id": str(self.sharma.id), "said_if_done": "हो गया।"})])
        self.say("Sharma ji wali ho gayi", model)
        self.assertEqual(PrivateTask.objects.get(id=self.sharma.id).status, Status.COMPLETED)
        model2 = _FakeModel([("undo", {})])
        d = self.say("nahi nahi, undo karo", model2)
        self.assertEqual(len(model2.requests), 1)
        self.assertEqual(PrivateTask.objects.get(id=self.sharma.id).status, Status.OPEN)
        self.assertTrue(d["spoken_reply"])

    def test_the_item_the_phone_spoke_about_is_the_focus_of_the_next_sentence(self):
        # His test, 29 Nov 2026: the phone said "Meeting with Sharma ji, 6 PM" on a tap, "isko 5 baje kar do" then moved
        # a WhatsApp task the thread had last touched. The tap now tells the brain what was spoken about.
        r = self.md_client.post("/api/v1/assistant/focus/", {"id": str(self.sharma.id), "scope": "private", "title": "Meeting with Sharma ji"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        model = _FakeModel([("move_item", {"id": str(self.sharma.id), "time": "17:00", "said_if_done": "शर्मा जी वाली 5 बजे कर दी।"})])
        self.say("isko 5 baje kar do", model)
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn(f'<refs focus="[{self.sharma.id}] ', turn)
        self.assertEqual(tu.to_local(PrivateTask.objects.get(id=self.sharma.id).due_at).hour, 17)
        # The next tap moves the focus on; the one before becomes "usko".
        self.md_client.post("/api/v1/assistant/focus/", {"id": str(self.mehta.id), "scope": "private", "title": "Meeting with Mehta ji"}, format="json")
        model2 = _FakeModel({"say": "कल 4 बजे।", "about": [str(self.mehta.id)]})
        self.say("ye kab hai", model2)
        turn2 = model2.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn(f'<refs focus="[{self.mehta.id}] ', turn2)
        self.assertIn(f'secondary="[{self.sharma.id}] ', turn2)

    def test_a_whatsapp_for_a_stranger_asks_for_the_number_and_the_number_saves_the_contact(self):
        # His ask, 29 Nov 2026: "Sir, number ya naam bata dijiye, main contact list mein bhi daal deta hoon" (in the
        # model's own words), then the number saves the person and a WhatsApp to that name goes to it.
        from core import whatsapp  # noqa: PLC0415
        from core.models import Contact  # noqa: PLC0415
        from core.tests_whatsapp import ON  # noqa: PLC0415

        with override_settings(**ON):
            def ask(results):
                fact = results["t1_0"]
                self.assertIn("ask for the number", fact.get("note", ""), fact)
                return {"say": "शर्मा जी का नंबर बता दीजिए, मैं कॉन्टैक्ट में भी डाल दूँगा।", "about": []}

            model = _FakeModel([("send_whatsapp", {"to": "Sharma ji", "text": "Kal 11 baje aa jaiye"})], ask)
            d = self.say("Sharma ji ko WhatsApp karo ki kal 11 baje aa jaiye", model)
            self.assertIn("नंबर", d["spoken_reply"])
            model2 = _FakeModel([("save_contact", {"name": "Sharma ji", "phone": "98765 43210", "note": "Sharma Traders", "said_if_done": "सेव कर दिया।"})])
            d2 = self.say("98765 43210, Sharma Traders wale", model2)
            self.assertEqual((len(model2.requests), d2["spoken_reply"]), (1, "सेव कर दिया।"))
            c = Contact.objects.get(owner=self.md)
            self.assertEqual((c.phone, c.note), ("919876543210", "Sharma Traders"))
            self.assertEqual(whatsapp.number_for(self.md, "Sharma ji"), ("919876543210", f"{c.name} (contact)"))

    def test_several_items_changed_in_one_breath_are_said_as_one_line(self):
        # His complaint, 30 Nov 2026: "jo meri 6 meeting hai aaj, 5 baje se rakh do" was read out six times. One line, on
        # the last call of the batch; a line per item anyway is cut to the last one.
        extra = [services.create_private_task(self.md, {"title": f"Meeting {n}", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                       "due_date": self.day, "due_time": time(9 + n, 0), "duration_minutes": 30}) for n in range(3)]
        calls = [("move_item", {"id": str(t.id), "time": f"{13 + n}:00"}) for n, t in enumerate(extra)]
        calls[-1][1]["said_if_done"] = "तीनों मीटिंग दोपहर 1 बजे से रख दीं।"
        model = _FakeModel(calls)
        d = self.say("meri teeno meetings 1 baje se rakh do", model)
        self.assertEqual((len(model.requests), d["speak_text"]), (1, "तीनों मीटिंग दोपहर 1 बजे से रख दीं।"))
        for n, t in enumerate(extra):
            self.assertEqual(tu.to_local(PrivateTask.objects.get(id=t.id).due_at).hour, 13 + n)
        model2 = _FakeModel([("move_item", {"id": str(t.id), "time": f"{9 + n}:00", "said_if_done": f"Meeting {n} {9 + n} baje kar di."}) for n, t in enumerate(extra)])
        d2 = self.say("sab wapas subah kar do", model2)
        self.assertEqual((len(model2.requests), d2["spoken_reply"]), (1, "Meeting 2 11 baje kar di."))

    def test_work_given_ends_in_one_round_with_the_engines_own_line(self):
        # 28 Nov 2026: "give work" always came back for a second round that only repeated the engine's "Sent to…" line.
        model = _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "GST return file karna", "date": _workday(1).isoformat()}]})])
        d = self.say("Nikki ko kal tak GST return file karne ka kaam do", model)
        self.assertEqual((len(model.requests), d["booked"]), (1, True))
        self.assertIn("Nikki", d["spoken_reply"])
        self.assertTrue(SharedTask.objects.filter(assignee_user=self.nikki).exists())

    def test_work_for_one_staff_member_ends_in_one_round_too(self):
        # 29 Nov 2026 (his live line): work for one panel staff member took two rounds, 10 s, when the model gave no
        # said_if_done; the engine's own "Sent to…" line now ends the round.
        model = _FakeModel([("give_work", {"items": [{"to": "Anil Verma", "title": "GST file", "date": _workday(1).isoformat()}]})])
        d = self.say("Anil Verma ko kal tak GST file ka kaam do", model)
        self.assertEqual((len(model.requests), d["booked"]), (1, True))
        self.assertEqual((d["spoken_reply"], d["speak_text"]), ("Sent to Anil Verma.", "Anil Verma को भेज दिया।"))
        self.assertTrue(SharedTask.objects.filter(staff__name="Anil Verma").exists())

    def test_with_one_model_for_every_turn_the_prompt_never_offers_an_escalate(self):
        # 28 Nov 2026: on GPT the strong model reads every turn; an escalate then went to the fixed engine's old reader
        # (11 s, an English "I'm fine" for "how are you"). With no stronger reading the prompt says so.
        model = _FakeModel({"say_en": "Ji Sir, boliye.", "say_hi": "जी सर, बोलिए।", "about": []})
        self.say("how are you", model)
        self.assertIn('{"escalate": true}', model.requests[0]["system"][0]["text"])
        model2 = _FakeModel({"say_en": "Ji Sir, boliye.", "say_hi": "जी सर, बोलिए।", "about": []})
        with override_settings(JARVIS_AI_ACT_STRONG_MODEL="claude-sonnet-5-5", JARVIS_AI_ACT_READ_MODEL="claude-sonnet-5-5"):
            d = self.say("kaise ho", model2)  # other words: the same sentence a moment later would be taken as the line's repeat
        text = model2.requests[0]["system"][0]["text"]
        self.assertNotIn("escalate", text)
        self.assertIn("never hand over", text)
        self.assertEqual(d["spoken_reply"], "Ji Sir, boliye.")
        # A question read by its own everyday model (1 Dec 2026) keeps the hand-over to the strong one.
        model3 = _FakeModel({"say": "Ji.", "about": []})
        with override_settings(JARVIS_AI_ACT_STRONG_MODEL="claude-sonnet-5-5", JARVIS_AI_ACT_READ_MODEL="claude-haiku-5-5"):
            self.say("aaj kitni meetings hain", model3)
        self.assertIn('{"escalate": true}', model3.requests[0]["system"][0]["text"])

    def test_past_the_time_budget_the_model_answers_from_what_it_has(self):
        # His test, 28 Nov 2026: "Ankur Sir ke tasks kab diye gaye the" ran six rounds and 45-68 s through panel report
        # after report while the phone gave up at 30 s. Past the budget the next round carries no tools and a note to answer.
        model = _FakeModel([("diary", {"day": "today"})],
                           {"say_en": "Ankur Sir ke tasks kab diye gaye, yeh panel mein nahi likha.", "say_hi": "अंकुर सर के टास्क कब दिए गए, यह पैनल में नहीं लिखा।", "about": []})
        with mock.patch("core.act.TIME_BUDGET_SECONDS", -1):
            d = self.say("Ankur Sir ko diye gaye tasks ki date batao", model)
        self.assertEqual(d["spoken_reply"], "Ankur Sir ke tasks kab diye gaye, yeh panel mein nahi likha.")
        self.assertNotIn("tool_choice", model.requests[0])
        self.assertEqual(model.requests[1]["tool_choice"], {"type": "none"})
        last = model.requests[1]["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in last], ["tool_result", "text"])
        self.assertIn("No more lookups", last[-1]["text"])

    def test_the_same_sentence_again_within_a_moment_is_that_turn_not_a_second_one(self):
        # The live line commits one sentence twice at a pause (28 Nov 2026): two brains ran on it, the thread kept one and
        # the line was said twice. The second arrival gets the first answer, marked duplicate, with nothing done again.
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "title": "GST review"})], lambda r: {"say_en": "Done: GST review.", "say_hi": "", "about": [sid]})
        d1 = self.say("Sharma ji wali meeting ka naam GST review rakh do", model)
        never = mock.Mock(side_effect=AssertionError("the second arrival must not reach the model"))
        d2 = self.say("Sharma ji wali meeting ka naam GST review rakh do", never)
        self.assertEqual((d1["spoken_reply"], d1.get("duplicate")), ("Done: GST review.", None))
        self.assertEqual((d2["spoken_reply"], d2["duplicate"]), ("Done: GST review.", True))
        self.assertEqual((len(model.requests), BrainThread.objects.get(user=self.md).turns), (2, 1))
        # The same words once the moment has passed are a new turn (a second "haan" to a second question).
        with mock.patch("core.act.SAME_TURN_SECONDS", -1):
            model3 = _FakeModel({"say_en": "Naam GST review hi hai.", "say_hi": "", "about": [sid]})
            d3 = self.say("Sharma ji wali meeting ka naam GST review rakh do", model3)
        self.assertEqual((d3["spoken_reply"], d3.get("duplicate")), ("Naam GST review hi hai.", None))

    def test_the_tools_carry_the_day_an_item_was_given_and_a_staff_members_phone_and_panel_tasks(self):
        # His test, 28 Nov 2026: "kab diye gaye the" found no date anywhere, and "Ankur Sir" in the panel's person_tasks
        # report only brought back the panel asking for a name; staff and team are one list, with numbers and emails.
        f = ask._Facts(self.md, True)  # noqa: SLF001
        sharma = next(i for i in f.own() if str(i["id"]) == str(self.sharma.id))
        self.assertEqual(f.brief(sharma)["given"], tu.today_local().isoformat())
        StaffMember.objects.create(external_id="u-77", name="Ankur Sir", department="Technical Team", designation="Executive",
                                   phone="+91 98765 43210", email="ankur@qtc.in", active=True)
        panel = mock.Mock()
        panel.person_tasks.return_value = [
            {"legacy_id": "T-84", "title": "Meeting with MD", "status": "todo", "priority": "normal", "due_at": "2026-11-30",
             "created_at": "2026-11-26T10:00:00+05:30", "sender_name": "Sir"},
            {"legacy_id": "T-10", "title": "Old one", "status": "done", "priority": "normal", "due_at": "", "created_at": "2026-11-01T09:00:00+05:30", "sender_name": "Sir"},
        ]
        with mock.patch("core.ask.tp_client", return_value=panel):
            by_report = ask.run_lookup(f, "panel", {"report": "person_tasks", "words": "Ankur Sir"})
            person = ask.run_lookup(f, "person", {"name": "Ankur Sir"})
        self.assertEqual((by_report["person"], by_report["open"], by_report["done"]), ("Ankur Sir", 1, 1))
        self.assertEqual(by_report["tasks"][0], {"id": "T-84", "title": "Meeting with MD", "status": "todo", "priority": "normal",
                                                 "due": "2026-11-30", "given": "2026-11-26", "from": "Sir"})
        panel.person_tasks.assert_called_with("u-77", status="all")
        staff = next(p for p in person["found"] if p.get("where"))
        self.assertEqual((staff["phone"], staff["email"], staff["panel_tasks"][0]["given"]), ("+91 98765 43210", "ankur@qtc.in", "2026-11-26"))

    def test_a_move_onto_another_meeting_asks_once_and_the_yes_moves_it(self):
        sid = str(self.sharma.id)

        def question(results):
            fact = results["t1_0"]
            self.assertEqual(fact["clash"][0]["title"], "Meeting with Mehta ji")
            self.assertEqual(fact["suggested"]["time"], "16:30")
            return {"say_en": "Aapki 4 baje Mehta ji ke saath meeting hai. Sharma ji ko 4:30 rakh dun?", "say_hi": "", "about": [sid]}

        d = self.say("Sharma ji wali ko 4 baje kar do",
                     _FakeModel([("move_item", {"id": sid, "date": self.day.isoformat(), "time": "16:00"})], question))
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).hour, 10)        # nothing moved before the answer
        self.assertFalse(d["booked"])
        self.assertIn("4:30 rakh dun", d["spoken_reply"])
        d = self.say("haan", _FakeModel([("move_item", {"id": sid, "date": self.day.isoformat(), "time": "16:30", "force": True})],
                                        lambda r: {"say_en": "Done: Meeting with Sharma ji, 4:30 PM.", "say_hi": "", "about": [sid]}))
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).strftime("%H:%M"), "16:30")
        self.assertTrue(d["booked"] and d["undo"])

    def test_a_question_is_answered_from_the_lookups_and_sets_the_cursor(self):
        def final(results):
            items = results["t1_0"]["items"]
            return {"say_en": f"{items[0]['title']} ke saath, kal 10:30 baje.", "say_hi": "", "about": [items[0]["id"]]}

        d = self.say("meri kal ki pehli meeting kaunsi hai", _FakeModel([("next_up", {"count": 1, "kinds": ["MEETING"]})], final))
        self.assertFalse(d["booked"])
        self.assertTrue(d["spoken_reply"].endswith("kal 10:30 baje."))
        self.assertEqual(services.last_view(self.md)["cursor"], 0)

    def test_work_for_one_person_goes_at_once_and_so_does_a_list_for_two(self):
        def relay(results):
            fact = results["t1_0"]
            self.assertTrue(fact.get("done"), fact)
            return {"say_en": fact.get("said") or "Bhej diya.", "say_hi": fact.get("said_hi") or "", "about": []}

        d = self.say("Nikki ko bolo GST file bhej de", _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "Send the GST file"}]})], relay))
        self.assertEqual(SharedTask.objects.get(title="Send the GST file").assignee_user, self.nikki)
        self.assertIn("Nikki has it", d["spoken_reply"])
        self.assertTrue(d["booked"])
        # Two things for two people go at once too (his rule, 28 Nov 2026: no list waiting for a yes).
        d = self.say("Nikki ko bolo ledger check kare aur Priya ko bolo courier bhej de",
                     _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "Check the ledger"}, {"to": "Priya", "title": "Send the courier"}]})], relay))
        self.assertTrue(SharedTask.objects.filter(title="Check the ledger", assignee_user=self.nikki).exists())
        self.assertTrue(SharedTask.objects.filter(title="Send the courier", assignee_user=self.pa).exists())
        self.assertEqual(d["engine"], "act")

    def test_the_same_work_for_several_people_is_sent_at_once_and_the_brain_says_the_line(self):
        # His rule (27 Nov 2026): the same work to several named people goes at once, one line naming them.
        # The line given with the call ends the turn at once (29 Nov 2026: no second round to repeat the engine's line).
        same = [{"to": "Nikki", "title": "Complete all your pending tasks by tomorrow"}, {"to": "Priya", "title": "Complete all your pending tasks by tomorrow"}]
        model = _FakeModel([("give_work", {"items": same, "send_now": True, "said_if_done": "Nikki aur Priya ko bhej diya.",
                                           "said_if_done_hi": "Nikki और Priya को भेज दिया।"})])
        d = self.say("in dono ko bolo kal tak apne saare pending task complete karein", model)
        self.assertEqual(SharedTask.objects.filter(title="Complete all your pending tasks by tomorrow").count(), 2)
        self.assertEqual({t.assignee_user_id for t in SharedTask.objects.filter(title="Complete all your pending tasks by tomorrow")}, {self.nikki.id, self.pa.id})
        self.assertEqual((d["spoken_reply"], len(model.requests)), ("Nikki aur Priya ko bhej diya.", 1))
        self.assertIn(d["speak_text"], ("Nikki aur Priya ko bhej diya.", "Nikki और Priya को भेज दिया।"))  # the twin of his language
        self.assertTrue(d["booked"] and d["undo"])
        self.assertFalse(d.get("batch"))

    def test_different_work_for_different_people_is_sent_at_once_and_said_in_the_brains_words(self):
        # His rule, 28 Nov 2026: clear work is never asked about ("bhej dun?"); different work for different people
        # goes at once, whatever the model said about send_now, and the line is the brain's own count-and-people line.
        model = _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "Check the ledger"}, {"to": "Priya", "title": "Send the courier"}], "send_now": False,
                                           "said_if_done": "2 kaam bhej diye: Nikki aur Priya ko."})])
        d = self.say("Nikki ko bolo ledger check kare aur Priya ko bolo courier bhej de", model)
        self.assertEqual((d["engine"], d["spoken_reply"], len(model.requests)), ("act", "2 kaam bhej diye: Nikki aur Priya ko.", 1))
        # Without a line of its own the engine's count line ends the turn, still in one round.
        model2 = _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "Call the vendor"}]})])
        d2 = self.say("Nikki ko bolo vendor ko call kare", model2)
        self.assertEqual((d2["spoken_reply"], len(model2.requests)), ("Nikki has it: Call the vendor.", 1))
        self.assertTrue(SharedTask.objects.filter(title="Check the ledger", assignee_user=self.nikki).exists())
        self.assertTrue(SharedTask.objects.filter(title="Send the courier", assignee_user=self.pa).exists())
        self.assertNotIn("bhej dun", d["spoken_reply"])

    def test_a_long_list_for_the_panel_is_queued_for_the_worker_and_said_as_on_its_way(self):
        # Three or more panel items in one breath (his rule, 28 Nov 2026): not carried to the panel one by one while
        # he waits; the commands are queued (the worker sends them within seconds) and the line says they are going.
        from core.models import IntegrationCommand

        def line(results):
            fact = results["t1_0"]
            self.assertTrue(fact.get("done") and fact.get("on_the_way"), fact)
            self.assertEqual(len(fact["sent"]), 3)
            self.assertIn("bhej raha hoon", fact["note"])
            return {"say_en": "3 kaam bhej raha hoon: Ramesh Kumar, Anil Verma aur Ramesh Yadav ko.", "say_hi": "", "about": []}

        items = [{"to": "Ramesh Kumar", "title": "Bank statement"}, {"to": "Anil Verma", "title": "GST file"}, {"to": "Ramesh Yadav", "title": "Vendor payment"}]
        model = _FakeModel([("give_work", {"items": items})], line)
        d = self.say("Ramesh Kumar ko bank statement, Anil Verma ko GST file aur Ramesh Yadav ko vendor payment ka kaam do", model)
        self.assertEqual(d["engine"], "act")
        tasks = SharedTask.objects.filter(assignee_type=SharedTask.Assignee.STAFF, title__in=["Bank statement", "GST file", "Vendor payment"])
        self.assertEqual(tasks.count(), 3)
        self.assertTrue(all(t.sync_state == SharedTask.Sync.PENDING for t in tasks))                      # not delivered here
        self.assertEqual(IntegrationCommand.objects.filter(task__in=tasks, state=IntegrationCommand.State.QUEUED).count(), 3)  # the worker's

    def test_send_now_waits_when_the_card_still_needs_an_answer(self):
        # A name nobody knows: nothing is sent; the brain gets what the card needs and asks in its own words.
        def line(results):
            fact = results["t1_0"]
            self.assertTrue(fact.get("card") and fact.get("needs"), fact)
            return {"say_en": "Aman kaun hai? Team mein nahi mila.", "say_hi": "", "about": []}

        model = _FakeModel([("give_work", {"items": [{"to": "Nikki", "title": "File the return"}, {"to": "Aman", "title": "File the return"}], "send_now": True})], line)
        d = self.say("Nikki aur Aman ko bolo return file karein", model)
        self.assertFalse(d.get("booked"))
        self.assertFalse(SharedTask.objects.filter(title="File the return").exists())
        self.assertEqual(d["spoken_reply"], "Aman kaun hai? Team mein nahi mila.")

    def test_a_yes_to_the_phones_question_ends_in_one_round_with_the_given_line(self):
        # 29 Nov 2026 (his first turn after a relaunch): a yes to "32 updates, shall I tell you?" took two rounds, 6.7 s;
        # the line given with the call now ends the turn, as for the sure writes.
        asked = {"kind": "offer", "text": "Sir, 2 reminders. Shall I tell you?",
                 "items": [{"id": "rem:1", "what": "reminder", "title": "Call the bank", "from": "", "question": None}]}
        model = _FakeModel([("answer_asked", {"decision": "yes", "said_if_done": "जी।"})])
        d = self.say_asked("haan batao", model, asked)
        self.assertEqual((len(model.requests), d["action"], d["speak_text"]), (1, "confirm_pending", "जी।"))

    def say_asked(self, text, model, asked, pending=None):
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", mock.Mock(side_effect=AssertionError("the fixed engine must not read this"))):
            body = {"text": text, "awaiting": 'JARVIS asked: "Sir, 2 reminders. Shall I tell you?"', "asked": asked, "pending": pending}
            r = self.md_client.post("/api/v1/assistant/interpret/", body, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_the_answer_to_a_count_is_read_by_the_brain_with_the_count_in_front_of_it(self):
        # 27 Nov 2026: "batao batao" used to go to the old classifier, which asked "kya bataun?". The brain now sees
        # what was asked and answers through answer_asked; the phone acts on the same draft shapes as before.
        asked = {"kind": "offer", "text": "Sir, 2 reminders. Shall I tell you?",
                 "items": [{"id": "rem:1", "what": "reminder", "title": "Call the bank", "from": "", "question": {"kind": "done", "en": "Done, or remind you later?"}},
                           {"id": "alert:7", "what": "message", "title": "Papers ready", "from": "Nikki", "question": None}]}
        model = _FakeModel([("answer_asked", {"decision": "yes"})], lambda r: {"say_en": "Ji.", "say_hi": "जी।", "about": []})
        d = self.say_asked("batao batao", model, asked)
        self.assertEqual((d["action"], d["engine"], d["asked_kind"]), ("confirm_pending", "act", "offer"))
        turn = model.requests[0]["messages"][-1]["content"][0]["text"]
        self.assertIn('<asked kind="count">JARVIS asked: "Sir, 2 reminders. Shall I tell you?"', turn)
        self.assertIn('[rem:1] reminder: "Call the bank" (its question: Done, or remind you later?)', turn)
        self.assertIn('[alert:7] message from Nikki: "Papers ready"', turn)
        self.assertIn("answer_asked", {t["name"] for t in model.requests[0]["tools"]})
        # Part of them: "sirf Nikki wala" → read_some with those keys; "20 minute baad" → snooze with the moment; no → cancel.
        d = self.say_asked("sirf Nikki wala", _FakeModel([("answer_asked", {"decision": "yes", "which": ["alert:7", "nope"]})]), asked)
        self.assertEqual((d["action"], d["read_keys"]), ("read_some", ["alert:7"]))
        d = self.say_asked("20 minute baad", _FakeModel([("answer_asked", {"decision": "later", "minutes": 20})],
                                                        lambda r: {"say_en": f"Theek hai, {r['t1_0']['until']}.", "say_hi": "", "about": []}), asked)
        self.assertEqual(d["action"], "snooze")
        until = tu.to_local(__import__("datetime").datetime.fromisoformat(d["snooze_until"]))
        self.assertAlmostEqual((until - tu.now_local()).total_seconds(), 20 * 60, delta=90)
        self.assertIn("Theek hai,", d["spoken_reply"])
        d = self.say_asked("nahi rehne do", _FakeModel([("answer_asked", {"decision": "no"})]), asked)
        self.assertEqual(d["action"], "cancel_pending")

    def test_an_instruction_said_over_a_count_is_done_and_the_count_stays(self):
        sid = str(self.sharma.id)
        asked = {"kind": "offer", "text": "Sir, one reminder. Shall I tell you?",
                 "items": [{"id": "rem:1", "what": "reminder", "title": "Call the bank", "from": "", "question": None}]}
        model = _FakeModel([("edit_item", {"id": sid, "priority": "URGENT"})], lambda r: {"say_en": "Done: Meeting with Sharma ji, urgent.", "say_hi": "", "about": [sid]})
        d = self.say_asked("Sharma ji wali ko urgent kar do", model, asked)
        self.assertEqual(d["action"], "answer")  # not an answer to the count: the phone leaves the count where it is
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.priority, "URGENT")

    def test_a_reminders_question_and_a_card_are_answered_the_same_way(self):
        asked = {"kind": "question", "text": "Done, or remind you later?", "title": "Call the bank", "question": {"kind": "done", "en": "Done, or remind you later?"}}
        d = self.say_asked("ho gaya", _FakeModel([("answer_asked", {"decision": "yes"})]), asked)
        self.assertEqual((d["action"], d["asked_kind"]), ("confirm_pending", "question"))
        card = {"action": "private_task", "title": "Call Mehta ji", "transcript": "Mehta ji ko call karna hai", "due_label": "tomorrow 11 AM"}
        model = _FakeModel([("answer_asked", {"decision": "yes"})])
        d = self.say_asked("haan save karo", model, {"kind": "card", "text": "save it?"}, pending=card)
        self.assertEqual(d["action"], "confirm_pending")
        self.assertIn('<asked kind="card">A card waits on the phone for a yes: Personal task: Call Mehta ji, tomorrow 11 AM', model.requests[0]["messages"][-1]["content"][0]["text"])

    def test_the_closed_app_count_goes_to_the_brain_too(self):
        from core import conversation
        conversation.turn(self.md, "", event="ask", about={"kind": "offer", "question": "Sir, 2 reminders. Shall I tell you?",
                                                           "items": [{"kind": "reminder", "key": "k1", "title": "Call the bank", "spoken": "Sir, call the bank.", "question": None},
                                                                     {"kind": "reminder", "key": "k2", "title": "Pay the vendor", "spoken": "Sir, pay the vendor.", "question": None}]})
        model = _FakeModel([("answer_asked", {"decision": "yes", "which": ["k2"]})], lambda r: {"say_en": "Ji.", "say_hi": "", "about": []})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", mock.Mock(side_effect=AssertionError("the fixed engine must not read this"))):
            r = conversation.turn(self.md, "vendor wala pehle sunao")
        self.assertTrue(r["show"].startswith("Sir, pay the vendor."), r)
        self.assertIn("one more. Shall I tell you?", r["show"])
        self.assertIn('[k1] reminder: "Call the bank"', model.requests[0]["messages"][-1]["content"][0]["text"])

    def test_work_in_the_staff_panel_cannot_be_taken_back_from_here_and_jarvis_says_so(self):
        # 27 Nov 2026: undo said "Undone" and the panel still had the tasks (its gateway has no cancel). Now the
        # record stays, and the line says where the work is.
        from core.models import StaffMember
        staff = StaffMember.objects.filter(active=True).first()
        task, _cmd = services.delegate_to_staff(self.md, {"title": "Send the GST file"}, staff, description="Send the GST file")
        actions_mod = __import__("core.actions", fromlist=["undo_last"])
        actions_mod.remember_done(self.md, [{"type": "shared", "id": str(task.id)}], task.title)
        out = actions_mod.undo_last(self.md)
        self.assertEqual(out["undone"], 0)
        self.assertEqual(out["kept"], ["Send the GST file"])
        self.assertIn(f"Send the GST file stays with {staff.name}: I can't take a panel task back from here", out["en"])
        self.assertTrue(SharedTask.objects.filter(id=task.id).exists())  # JARVIS's record stays: the lists never disagree
        # "Nikki ka wo task hata do": the brain is told the same, and the task stays open.
        def line(results):
            fact = results["t1_0"]
            self.assertEqual(fact["cancelled"], [])
            self.assertEqual(fact["in_panel"][0]["title"], "Send the GST file")
            return {"say_en": f"Wo {staff.name} ke panel mein hai, yahan se cancel nahi hota.", "say_hi": "", "about": []}
        d = self.say("GST wala task hata do", _FakeModel([("cancel_items", {"ids": [str(task.id)]})], line))
        self.assertFalse(d["booked"])
        self.assertEqual(SharedTask.objects.get(id=task.id).status, "OPEN")
        self.assertIn("panel", d["spoken_reply"])

    def test_unsure_hands_the_same_turn_fresh_to_the_strong_model(self):
        sid = str(self.sharma.id)
        model = _FakeModel({"escalate": True}, [("edit_item", {"id": sid, "priority": "URGENT"})],
                           lambda r: {"say_en": "Done: Meeting with Sharma ji, urgent.", "say_hi": "", "about": [sid]})
        d = self.say("isko urgent kar do", model)
        self.assertEqual([r["model"] for r in model.requests], ["claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-5"])
        self.sharma.refresh_from_db()
        self.assertEqual((self.sharma.priority, d["model"]), ("URGENT", "claude-opus-5-5"))
        self.assertNotIn("escalate", json.dumps(model.requests[1]["messages"]))  # the weak reading is not in its thread

    def test_when_the_model_cannot_be_reached_the_fixed_engine_reads_the_sentence(self):
        read = _cmd(intent="change_task", target_refs=[str(self.sharma.id)], changed_fields=["priority"], priority="HIGH", spoken_reply="Ji Sir.")
        d = self.say("Sharma wali ko high priority kar do", _Down(), brain=mock.Mock(return_value=read))
        self.assertNotEqual(d.get("engine"), "act")
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.priority, "HIGH")
        self.assertFalse(BrainThread.objects.filter(user=self.md, turns__gt=0).exists())

    def test_what_has_no_tool_is_handed_to_the_fixed_engine(self):
        read = _cmd(intent="set_setting", setting_key="wakeWord", setting_value="OK Boss", spoken_reply="Ji Sir, ab OK Boss boliye.")
        brain = mock.Mock(return_value=read)
        d = self.say("ab mujhe OK Boss bolke bulao", _FakeModel([("old_engine", {})]), brain=brain)
        self.assertEqual((d["engine"], brain.call_count), ("act", 1))

    def test_the_live_line_sends_the_sentence_through_talk_and_a_card_keeps_the_fixed_engine(self):
        secret = {"value": "xai-short-lived-token", "expires_at": 0}
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.xai.configured", return_value=True), \
                mock.patch("core.xai.client_secret", return_value=secret):
            r = self.md_client.get("/api/v1/assistant/live/session/")
        self.assertEqual(r.status_code, 200, r.content)
        sess = r.json()["session"]
        self.assertEqual({t["name"] for t in sess["tools"] if t.get("type") == "function"}, {"talk", "setting", "screen", "briefing", "dismiss", "end"})
        self.assertIn("talk for everything the speaker says", sess["instructions"])
        sid = str(self.sharma.id)
        model = _FakeModel([("edit_item", {"id": sid, "title": "Test budget review"})],
                           lambda r: {"say_en": "Done: Test budget review.", "say_hi": "हो गया: Test budget review।", "about": [sid]})
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", side_effect=AssertionError("the fixed engine must not read this")):
            r = self.md_client.post("/api/v1/assistant/live/tool/", {"name": "talk", "arguments": {"said": "Sharma ji wali meeting ko Test budget review naam do"}}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d["spoken_reply"], "Done: Test budget review.")
        self.assertIn(d["say"], ("Done: Test budget review.", "हो गया: Test budget review।"))  # the voice reads the twin of the speaker's language
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.title, "Test budget review")
        # A card waiting on the phone keeps the fixed engine: "haan" through talk is read by it, never by the thread.
        with mock.patch("core.ai_brain.ai_available", return_value=True), \
                mock.patch("core.act._client", side_effect=AssertionError("the thread must not read this")), \
                mock.patch("core.ai_brain.interpret", return_value=_cmd(intent="confirm_pending")) as brain:
            r = self.md_client.post("/api/v1/assistant/live/tool/", {"name": "talk", "arguments": {"said": "haan"}, "awaiting": "JARVIS asked: save it?",
                                                                      "pending": {"action": "private_task", "title": "x", "transcript": "x"}}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(brain.called)


@unittest.skipUnless(os.environ.get("JARVIS_REAL_BRAIN_TESTS") == "1", "set JARVIS_REAL_BRAIN_TESTS=1 to run against the real models")
@override_settings(JARVIS_AI_ENABLED=True, JARVIS_AI_ACT_ENABLED=True)
class ActBankTests(BaseCase):
    """His sentences against the real models (the bank): a rename, a move onto a clash and its yes, "abhi"."""

    def setUp(self):
        super().setUp()
        self.day = _workday(1)
        self.sharma = services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                             "due_date": self.day, "due_time": time(10, 30), "duration_minutes": 30})
        self.mehta = services.create_private_task(self.md, {"title": "Meeting with Mehta ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                            "due_date": self.day, "due_time": time(16, 0), "duration_minutes": 30})

    def say(self, text):
        r = self.md_client.post("/api/v1/assistant/interpret/", {"text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d.get("engine"), "act", d.get("spoken_reply"))
        return d

    def test_rename_move_with_clash_and_now(self):
        self.assertTrue(act.enabled())
        d = self.say("Sharma ji wali meeting ka naam Test GST review rakh do")
        self.sharma.refresh_from_db()
        self.assertEqual(self.sharma.title, "Test GST review", d["spoken_reply"])
        d = self.say("Test GST review wali ko 4 baje kar do")
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).hour, 10, d["spoken_reply"])     # a clash: asked, not moved
        self.assertIn("Mehta", d["spoken_reply"])
        d = self.say("haan")
        self.sharma.refresh_from_db()
        self.assertEqual(tu.to_local(self.sharma.due_at).strftime("%H:%M"), "16:30", d["spoken_reply"])
        d = self.say("Mehta ji wali meeting abhi kar do")
        self.mehta.refresh_from_db()
        self.assertLess(abs((tu.to_local(self.mehta.due_at) - tu.now_local()).total_seconds()), 180, d["spoken_reply"])
