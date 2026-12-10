"""The task-management lanes (core/lanes.py, 8 Dec 2026): done, cancel, move, longer, urgent, undo, questions about one
item, the pending list, the cards — read by pattern, done through the brain's own tools, no model; what is not clear
steps aside with nothing written."""
import re
from datetime import time, timedelta
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import override_settings

from core import act, assistant, lanes, livevoice, quick, services
from core import timeutils as tu
from core.models import BrainRefs, BrainThread, Kind, PendingAsk, Priority, PrivateTask, Status
from core.tests import BaseCase, _workday


def _task(pk):
    return PrivateTask.objects.get(pk=pk)


@override_settings(JARVIS_LANES=True)  # off by default under the test runner (settings.py): the engine's own suites read their sentences
class TaskLaneTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.day = _workday(2)
        self.demat = services.create_private_task(self.md, {"title": "Demat format update karna", "kind": Kind.TASK, "priority": Priority.NORMAL})
        self.sharma = services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                            "due_date": self.day, "due_time": time(10, 0), "duration_minutes": 45})
        self.verma = services.create_private_task(self.md, {"title": "Meeting with Verma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                                           "due_date": self.day, "due_time": time(15, 0), "duration_minutes": 30})
        self.letters = services.create_private_task(self.md, {"title": "Appointment letters sign karne hain", "kind": Kind.TASK, "priority": Priority.HIGH,
                                                             "due_date": tu.today_local()})

    def test_done_by_the_items_words(self):
        with mock.patch("core.act.run") as brain:
            d = lanes.try_lanes(self.md, "Appointment letters ho gaye")
        brain.assert_not_called()
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Done: Appointment letters", d["reply_en"])
        self.assertIn("हो गया", d["reply_hi"])
        self.assertEqual(_task(self.letters.pk).status, Status.COMPLETED)
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(self.letters.pk))  # "isko" next means it
        self.assertEqual(BrainThread.objects.get(user=self.md, day=tu.today_local()).turns, 1)  # the thread knows

    def test_cancel_then_undo(self):
        d = lanes.try_lanes(self.md, "Verma ji wali cancel kar do")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Cancelled: Meeting with Verma ji", d["reply_en"])
        self.assertEqual(_task(self.verma.pk).status, Status.CANCELLED)
        d = lanes.try_lanes(self.md, "undo")
        self.assertEqual(d["engine"], "lane")
        self.assertNotEqual(_task(self.verma.pk).status, Status.CANCELLED)

    def test_move_by_time_by_day_and_by_a_span(self):
        d = lanes.try_lanes(self.md, "Demat wala subah 9 baje rakh do")  # "subah": the hour is the morning whatever the clock says now
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Done: Demat format update karna", d["reply_en"])
        self.assertEqual(tu.to_local(_task(self.demat.pk).due_at).strftime("%H:%M"), "09:00")
        d = lanes.try_lanes(self.md, f"Demat wala {self.day:%A} kar do")
        self.assertEqual(d["engine"], "lane")
        self.assertEqual(_task(self.demat.pk).due_date, self.day)
        # "use" is the item in focus (the one just moved); "12 se 1" is noon and an hour
        d = lanes.try_lanes(self.md, "use aaj 12 se 1 kar do")
        self.assertEqual(d["engine"], "lane")
        moved = _task(self.demat.pk)
        self.assertEqual((moved.due_date, tu.to_local(moved.due_at).strftime("%H:%M"), moved.estimated_minutes), (tu.today_local(), "12:00", 60))

    def test_a_move_onto_another_meeting_asks_the_clash_question_with_its_plan(self):
        d = lanes.try_lanes(self.md, "Verma ji wali subah 10 baje kar do")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Sharma ji", d["reply_en"])
        self.assertIn("रख दूँ", d["reply_hi"])
        self.assertEqual(tu.to_local(_task(self.verma.pk).due_at).strftime("%H:%M"), "15:00")  # nothing moved yet
        row = PendingAsk.objects.get(user=self.md, status=PendingAsk.Status.OPEN)
        self.assertEqual((row.kind, row.plan["tool"], row.plan["target"]), (PendingAsk.Kind.CLASH, "move_item", str(self.verma.pk)))
        self.assertEqual(BrainRefs.objects.get(user=self.md).secondary["id"], str(self.sharma.pk))  # "usko" = the one in the way
        # "haan": the time offered, by code (10 Dec 2026), no model.
        with mock.patch("core.act.run") as brain:
            d = lanes.try_lanes(self.md, "haan theek hai")
        brain.assert_not_called()
        self.assertIn("Done: Meeting with Verma ji", d["reply_en"])
        self.assertEqual(tu.to_local(_task(self.verma.pk).due_at).strftime("%H:%M"), row.plan["suggested"]["time"])
        self.assertEqual(PendingAsk.objects.get(pk=row.pk).status, PendingAsk.Status.ANSWERED)

    def test_two_matches_become_the_which_one_question(self):
        services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "priority": Priority.NORMAL,
                                               "due_date": self.day + timedelta(days=1), "due_time": time(16, 0)})
        with mock.patch("core.act.run") as brain:
            d = lanes.try_lanes(self.md, "Sharma ji wali cancel kar do")
        brain.assert_not_called()
        # The fixed engine's own question: its candidates ride on the phone, and "dono" / "pehli" next is read by the engine
        self.assertTrue(d["needs_clarification"], d["spoken_reply"])
        self.assertEqual(len(d["target_candidates"]), 2)
        self.assertIn("Meeting with Sharma ji", d["spoken_reply"])
        self.assertEqual(PrivateTask.objects.filter(owner=self.md, status=Status.CANCELLED).count(), 0)
        self.assertFalse(PendingAsk.objects.filter(user=self.md).exists())

    def test_questions_about_the_item_in_focus_and_about_one_by_words(self):
        act.set_focus(self.md, str(self.sharma.pk), "private", self.sharma.title)
        d = lanes.try_lanes(self.md, "kiske saath rakhi hai ye meeting jo tumne abhi rakhi")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Meeting with Sharma ji", d["reply_en"])
        self.assertIn("10", d["reply_en"])
        d = lanes.try_lanes(self.md, "Verma ji wali kab hai?")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Meeting with Verma ji", d["reply_en"])
        self.assertIn("3", d["reply_en"])
        d = lanes.try_lanes(self.md, "Sharma ji wali meeting kitne baje hai")
        self.assertIn("10", d["reply_en"])
        d = lanes.try_lanes(self.md, "Demat wala kab hai")
        self.assertIn("no time yet", d["reply_en"])

    def test_longer_and_urgent(self):
        d = lanes.try_lanes(self.md, "Sharma ji wali meeting ko 2 ghante ka kar do")
        self.assertEqual(d["engine"], "lane")
        self.assertEqual(_task(self.sharma.pk).estimated_minutes, 120)
        self.assertIn("2 h", d["reply_en"])
        act.set_focus(self.md, str(self.demat.pk), "private", self.demat.title)
        d = lanes.try_lanes(self.md, "ye kaam urgent hai")
        self.assertEqual(d["engine"], "lane")
        self.assertEqual(_task(self.demat.pk).priority, Priority.URGENT)

    def test_the_pending_list_and_the_cards(self):
        services.create_private_task(self.md, {"title": "SBI ka OTP mail par aane ka setting", "kind": Kind.TASK, "priority": Priority.NORMAL,
                                               "due_date": tu.today_local() - timedelta(days=3)})
        d = lanes.try_lanes(self.md, "purane kitne task pending hain")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("1 pending from earlier: SBI ka OTP", d["reply_en"])
        d = lanes.try_lanes(self.md, "aaj ka plan dikhao")
        self.assertEqual((d["engine"], d["reply_en"]), ("lane", "Here it is."))
        self.assertIsNotNone(d["view"])
        d = lanes.try_lanes(self.md, "meri team dikhao")
        self.assertIsNotNone(d["view"])

    def test_what_stays_with_the_model(self):
        for text in ("kal 3 baje Sharma ji ke saath follow-up meeting rakh do",  # a new meeting, not a move of the one that exists
                     "Mansi ko kab diya tha", "SBI wala abhi nahi ho payega, kal subah kar do", "Gupta ji kaun hain",
                     "Zubin wala ho gaya", "Electricity bill kitna hai", "Sharma ji ko bolo ki report bhej de"):
            self.assertIsNone(lanes.try_task(self.md, text), text)
        self.assertEqual(tu.to_local(_task(self.sharma.pk).due_at).strftime("%H:%M"), "10:00")

    def test_the_phone_path_runs_the_lanes_before_the_model_and_only_on_a_plain_sentence(self):
        with mock.patch("core.act.run") as brain:
            d = assistant.build_draft(self.md, "Appointment letters ho gaye")
        brain.assert_not_called()
        self.assertEqual(d["engine"], "lane")
        with mock.patch("core.lanes.try_lanes") as fast:
            assistant.build_draft(self.md, "haan", asked={"kind": "offer", "items": []})
            assistant.build_draft(self.md, "haan", awaiting="a card")
        fast.assert_not_called()
        # The live line's hand-over goes through the same door
        d = livevoice.run_tool(self.md, "talk", {"said": "Verma ji wali kab hai"})
        self.assertEqual(d["engine"], "lane")
        self.assertIn("Verma ji", d["say"])

    def test_the_end_of_the_conversation_and_free_time_in_other_words(self):
        with mock.patch("core.act.run") as brain:
            d = lanes.try_lanes(self.md, "Thank you, bas.")
            free = lanes.try_lanes(self.md, "kal main free hoon?")
            pending = lanes.try_lanes(self.md, "ab purane kitne pending hain?")
        brain.assert_not_called()
        self.assertEqual(d["action"], "end")
        self.assertEqual(free["engine"], "quick")
        self.assertEqual(pending["engine"], "lane")
        # "main free hoon kya abhi" is the free-now shape (its answer depends on the clock, so the shape alone is checked)
        self.assertEqual(quick.shape_of("main free hoon kya abhi?"), "free_now")

    def test_the_day_words_reach_the_weekdays(self):
        d = quick.answer(self.md, f"{self.day:%A} kya hai")
        self.assertIsNotNone(d)
        self.assertIn("2 meetings", d["reply_en"])
        self.assertIsNotNone(quick.answer(self.md, "parso kya hai"))
        self.assertIsNotNone(quick.answer(self.md, f"{self.day:%A} kitni meetings hain"))

    def test_the_week_the_month_and_what_got_done(self):
        week_word = "is hafte" if self.day - timedelta(days=self.day.weekday()) == tu.today_local() - timedelta(days=tu.today_local().weekday()) else "next week"
        with mock.patch("core.act.run") as brain:
            d = lanes.try_lanes(self.md, f"{week_word} kya kya hai")
            c = lanes.try_lanes(self.md, f"{week_word} kitni meetings hain")
            m = lanes.try_lanes(self.md, f"{self.day:%B} mein kya hai")
        brain.assert_not_called()
        self.assertEqual(d["engine"], "lane")
        self.assertIn("week", d["reply_en"].lower())
        self.assertIsNotNone(d["view"])  # the week card rides along
        self.assertRegex(c["reply_en"], r"\d meetings")
        self.assertEqual(m["engine"], "lane")
        # what got done: today, then yesterday
        services.update_private_task(self.md, str(self.letters.pk), {"status": Status.COMPLETED}, _task(self.letters.pk).version)
        d = lanes.try_lanes(self.md, "aaj kya kya ho gaya")
        self.assertEqual(d["engine"], "lane")
        self.assertIn("1 done today: Appointment letters", d["reply_en"])
        PrivateTask.objects.filter(pk=self.letters.pk).update(completed_at=tu.now_local() - timedelta(days=1))
        d = lanes.try_lanes(self.md, "kal kya ho gaya tha")
        self.assertIn("1 done yesterday: Appointment letters", d["reply_en"])
        self.assertIn("Nothing got done today", lanes.try_lanes(self.md, "aaj kya kya ho gaya")["reply_en"])
        # As the phone's recogniser writes them (9 Dec 2026): Devanagari with a hyphen, a trailing "hai"
        for said in ("आज क्या-क्या हो गया", "aaj kya kya ho gaya hai", "Aaj kya-kya ho gaya?"):
            self.assertEqual(lanes.try_lanes(self.md, said)["engine"], "lane", said)
        for said in ("इस हफ्ते क्या-क्या है", "is hafte kya-kya hai", "आज क्या-क्या है"):
            self.assertIsNotNone(lanes.try_lanes(self.md, said), said)
        self.assertIsNone(lanes.try_task(self.md, "Demat wala ho gaya tha"))  # an item named, not a day: not this lane (and not done either: a question)

    def test_a_time_of_day_the_urgent_ones_the_first_and_the_last_and_what_comes_after(self):
        urgent = services.create_private_task(self.md, {"title": "Pay the vendor", "kind": Kind.TASK, "priority": Priority.URGENT, "due_date": tu.today_local()})
        with mock.patch("core.act.run") as brain:
            at = lanes.try_lanes(self.md, f"{self.day:%A} subah 10 baje kya hai")
            u = lanes.try_lanes(self.md, "aaj urgent kya hai")
            first = lanes.try_lanes(self.md, f"{self.day:%A} ki pehli meeting kab hai")
            last = lanes.try_lanes(self.md, f"{self.day:%A} ki last meeting kab hai")
        brain.assert_not_called()
        self.assertIn("Meeting with Sharma ji", at["reply_en"])
        self.assertIn("Pay the vendor", u["reply_en"])
        self.assertIn("Meeting with Sharma ji", first["reply_en"])
        self.assertIn("Meeting with Verma ji", last["reply_en"])
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(self.verma.pk))
        act.set_focus(self.md, str(self.sharma.pk), "private", self.sharma.title)
        d = lanes.try_lanes(self.md, "uske baad kya hai")
        self.assertIn("Meeting with Verma ji", d["reply_en"])
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(self.verma.pk))
        self.assertIn("Nothing after that", lanes.try_lanes(self.md, "uske baad kya hai")["reply_en"])

    def test_his_phones_spellings_reach_the_lanes(self):
        # 10 Dec 2026: "btao", "kl", "bje", "h", "k saath" kept these from the lanes; "Ankur sir" is Ankur.
        services.add_contact(self.md, "Ankur", "partner", "70561 23456")
        with mock.patch("core.act.run") as brain:
            num = lanes.try_lanes(self.md, "Ankur sir ka number btao")
            first = lanes.try_lanes(self.md, f"{self.day:%A} pehli meeting kiske saath h")
            at = lanes.try_lanes(self.md, f"{self.day:%A} subah 10 bje kiske saath meeting h")
        brain.assert_not_called()
        self.assertIn("70561 23456", num["reply_en"])
        self.assertIn("Meeting with Sharma ji", first["reply_en"])
        self.assertIn("Meeting with Sharma ji", at["reply_en"])

    def test_an_amount_and_who_someone_is(self):
        bill = services.create_private_task(self.md, {"title": "Office ka electricity bill", "kind": Kind.PAYMENT, "priority": Priority.NORMAL,
                                                     "due_date": self.day, "amount": 18400})
        services.add_contact(self.md, "Gupta ji", "Letterhead printer", "")
        with mock.patch("core.act.run") as brain:
            a = lanes.try_lanes(self.md, "Electricity bill kitna hai")
            w = lanes.try_lanes(self.md, "Gupta ji kaun hain")
        brain.assert_not_called()
        self.assertIn("18,400", a["reply_en"])
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(bill.pk))
        self.assertIn("Letterhead printer", w["reply_en"])
        self.assertIsNone(lanes.try_task(self.md, "Zubin kaun hai"))  # nobody known: the model's
        self.assertIsNone(lanes.try_task(self.md, "Demat wala kitna hai"))  # no amount on it: the model's

    def test_the_small_words_between_the_day_and_the_thing_do_not_matter(self):
        # 9 Dec 2026: "theek hai, kal ki meri meeting batao" took the model's minute because "ki meri" was two small words
        for said in ("theek hai, kal ki meri meeting batao", "kal ke sab kaam batao", "aaj ki saari meetings kya hain",
                     f"{self.day:%A} ki meri sab meetings batao", "kal ki meri kitni meetings hain", "kal meri meetings kitni hain"):
            self.assertIn(quick.shape_of(said), ("day_list", "count"), said)
        d = quick.answer(self.md, f"theek hai, {self.day:%A} ki meri meeting batao")
        self.assertIn("2 meetings", d["reply_en"])


@override_settings(JARVIS_LANES=True)
class DemoCoverageTests(BaseCase):
    """The 100 questions of the client demo (deploy/DEMO-QA.md) on the demo data (manage.py seed_demo), in their order,
    each through the lanes alone: which stage answers it, and how many never need a model. The table goes to the log so
    the measurement is read with the run; the floor keeps a regression from passing quietly."""

    FLOOR = 0.40  # 52 of 99 in the afternoon, 47 late at night (passed items count as late then): the table is the point

    def test_how_many_of_the_demo_questions_the_lanes_answer(self):
        call_command("seed_demo", clean=True, verbosity=0)
        text = (Path(__file__).resolve().parents[2] / "deploy" / "DEMO-QA.md").read_text(encoding="utf-8")
        questions = [(int(n), q) for n, q in re.findall(r"^(\d+)\. \*\*(.+?)\*\*", text, flags=re.MULTILINE)]
        self.assertGreaterEqual(len(questions), 90)
        rows, answered = [], 0
        for n, q in questions:
            said = re.sub(r"^\(.*?\)\s*", "", q).strip()  # "(tap the orb) Hello." → "Hello."
            with mock.patch("core.act.run") as brain:
                d = lanes.try_lanes(self.md, said)
            brain.assert_not_called()
            stage = (d or {}).get("engine") or (d or {}).get("intent") or "model"
            if d is not None:
                answered += 1
            rows.append(f"{n:3} {stage:7} {said[:60]:60} {((d or {}).get('reply_en') or '')[:70]}")
        share = answered / len(questions)
        table = "\n".join(["", "the demo's questions through the lanes (no model):", *rows, f"lanes answered {answered} of {len(questions)} ({share:.0%})"])
        print(table.encode("ascii", "replace").decode())  # a Windows console cannot print a rupee sign; the table is a log, not an assertion
        self.assertGreaterEqual(share, self.FLOOR, f"the lanes answered only {answered} of {len(questions)}")
