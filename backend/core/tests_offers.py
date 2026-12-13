"""Suggestions that end in an offer a yes carries out (core/suggest.py, 12 Dec 2026, his ask: "every time at the end of
the Jarvis response ... 'आप अभी इतने बजे तक फ्री हैं, आप ये काम कर सकते हैं, अगर आप कहें तो क्या मैं ये आपके लिए आज
शेड्यूल कर दूँ' ... and listens properly ... make it bulletproof").

The offer: the work that fits his free time, put there on a yes (the slot checked again first); a team member's late
work, a reminder sent to them on a yes. "Haan" is read by code and carried out once; "nahi" drops it for the day; another
subject lets it lapse; an offer not answered in two minutes lapses by itself; the same thing is not offered again too
soon, and two noes in a row quiet all offers for a while. No model is called anywhere here."""
from datetime import time, timedelta
from datetime import timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from . import act, ask, assistant, lanes, quick, services, suggest
from . import timeutils as tu
from .models import Alert, Kind, PendingAsk, PrivateTask, SharedTask
from .tests import BaseCase
from .tests_suggest import _Facts, _item


@override_settings(JARVIS_OFFERS=True)
class OfferLineTests(TestCase):
    """The lines, from facts set by hand."""

    def setUp(self):
        cache.clear()
        self.now = tu.now_local().replace(hour=11, minute=0, second=0, microsecond=0)
        self.today = self.now.date()
        self.letter = _item(1, "Appointment letter", priority="HIGH", due=self.today - timedelta(days=1), overdue=True, minutes=30)
        self.gst = _item(2, "GST return", due=self.today - timedelta(days=3), overdue=True, staff="Ajay")  # a panel staff member
        self.report = _item(5, "Sales report", due=self.today - timedelta(days=2), overdue=True, staff="Mansi")
        self.report["assignee"]["user_id"] = 77  # a JARVIS account: a message reaches her

    def test_the_free_time_ends_in_the_offer_to_schedule_it(self):
        f = _Facts(self.now, overdue=[self.letter], delegated=[self.gst])
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]}, offers=True)
        # The other thing first, then the free time and what fits, and the question last: "haan" next answers it.
        self.assertEqual(tip.hi, "Ajay का काम GST return 3 दिन से late है, उनसे एक बार पूछ लेना सही रहेगा। "
                                 "अभी साढ़े 12 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं। "
                                 "आप कहें तो इसे आज सवा 11 बजे के लिए शेड्यूल कर दूँ?")
        self.assertTrue(tip.en.endswith("You're free now until 12:30 PM, a good time for Appointment letter. Shall I schedule it for 11:15 AM today?"))
        self.assertEqual(tip.offer.plan, {"kind": "fit", "id": "1", "title": "Appointment letter", "date": self.today.isoformat(),
                                          "time": "11:15", "minutes": 30, "version": None})
        self.assertEqual(tip.keys, ["staff:2"])

    def test_a_team_members_late_work_ends_in_the_offer_to_remind_them(self):
        f = _Facts(self.now, delegated=[self.report])
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": []}, offers=True)
        self.assertEqual(tip.hi, "Mansi का काम Sales report 2 दिन से late है। आप कहें तो उन्हें reminder भेज दूँ?")
        self.assertEqual(tip.offer.plan["kind"], "nudge")
        self.assertEqual(tip.offer.plan["to"], 77)

    def test_no_offer_for_panel_staff_and_none_without_offers(self):
        f = _Facts(self.now, delegated=[self.gst])
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": []}, offers=True)
        self.assertEqual(tip.hi, "Ajay का काम GST return 3 दिन से late है, उनसे एक बार पूछ लेना सही रहेगा।")
        self.assertIsNone(tip.offer)
        # Without offers the lines are exactly as before (11 Dec 2026).
        f = _Facts(self.now, overdue=[self.letter])
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]})
        self.assertEqual(tip.hi, "अभी साढ़े 12 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं।")
        self.assertIsNone(tip.offer)

    def test_the_switch_turns_the_question_off_and_keeps_the_lines(self):
        f = _Facts(self.now, overdue=[self.letter])
        with self.settings(JARVIS_OFFERS=False):
            tip = suggest.for_day(f, self.today, {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]}, offers=True)
        self.assertEqual(tip.hi, "अभी साढ़े 12 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं।")
        self.assertIsNone(tip.offer)

    def test_work_that_no_longer_fits_from_now_is_not_offered(self):
        f = _Facts(self.now.replace(hour=12, minute=10), overdue=[self.letter])
        # 12:10 to 12:40: half an hour, but from five minutes on, on a quarter hour, 12:15 + 30 min runs past 12:40.
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": [{"from": "12:10", "to": "12:40", "minutes": 30}]}, offers=True)
        self.assertIsNone(tip.offer)
        self.assertFalse(tip.hi.endswith("?"))

    def test_the_same_offer_rests_and_two_noes_quiet_them_all(self):
        f = _Facts(self.now, overdue=[self.letter])
        free = {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]}
        cache.set(suggest._key(f.user, "fit:1"), 1)  # noqa: SLF001 — offered a moment ago
        self.assertIsNone(suggest.for_day(f, self.today, free, offers=True).offer)
        cache.clear()
        suggest.answered(f.user, {"key": "fit:9"}, yes=False)
        self.assertFalse(suggest.quiet(f.user))
        self.assertIsNotNone(suggest.for_day(f, self.today, free, offers=True).offer)
        suggest.answered(f.user, {"key": "fit:8"}, yes=False)
        self.assertTrue(suggest.quiet(f.user))
        self.assertIsNone(suggest.for_day(f, self.today, free, offers=True).offer)

    def test_a_yes_clears_the_run_of_noes(self):
        user = SimpleNamespace(pk=4243)
        suggest.answered(user, {"key": "fit:1"}, yes=False)
        suggest.answered(user, {}, yes=True)
        suggest.answered(user, {"key": "fit:2"}, yes=False)
        self.assertFalse(suggest.quiet(user))

    def test_the_short_lead_when_the_answer_already_said_the_window(self):
        f = _Facts(self.now, overdue=[self.letter])
        free = {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]}
        tip = suggest.offer_tip(f, self.today, free, short_if="हाँ, साढ़े 12 बजे तक फ्री हैं।")
        self.assertEqual(tip.hi, "उसमें Appointment letter कर सकते हैं। आप कहें तो इसे आज सवा 11 बजे के लिए शेड्यूल कर दूँ?")
        tip = suggest.offer_tip(f, self.today, free)
        self.assertTrue(tip.hi.startswith("अभी साढ़े 12 बजे तक आप फ्री हैं, उसमें Appointment letter"))


class OfferReadingTests(SimpleTestCase):
    def test_his_answer_read_by_code(self):
        for said in ("haan", "Haan ji", "हाँ", "हाँ कर दो", "ok", "ok sir", "theek hai kar do", "yes please", "जी", "bilkul",
                     "haan bhej do", "हाँ, शेड्यूल कर दो", "ji haan", "Okay, kar dijiye."):
            self.assertEqual(lanes.offer_reading(said), "yes", said)
        for said in ("nahi", "nahi ji", "नहीं", "abhi nahi", "rehne do", "no thanks", "मत करो", "No, thank you."):
            self.assertEqual(lanes.offer_reading(said), "no", said)
        # A yes or no with more in it, or a time of his own: the brain reads it, with the offer in front of it.
        for said in ("haan par 4 baje", "nahi kal rakh do", "4 baje kar do", "ok thank you", "haan aur kal ka schedule batao"):
            self.assertEqual(lanes.offer_reading(said), "more", said)
        # Another subject: the offer lapses and the sentence is read as it would have been.
        for said in ("kal ka schedule batao", "Aman ka number", "bas", "thank you", "aaj ki meetings batao"):
            self.assertEqual(lanes.offer_reading(said), "", said)


@override_settings(JARVIS_READER=False, JARVIS_LANES=True, JARVIS_OFFERS=True)
class OfferFlowTests(BaseCase):
    """The day's list ends in the offer; his answer next, through the same door every sentence takes."""

    def setUp(self):
        super().setUp()
        real = services.get_prefs
        patcher = mock.patch.object(services, "get_prefs", side_effect=lambda u: {**real(u), "weeklyOff": []})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tomorrow = tu.today_local() + timedelta(days=1)
        services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "due_date": self.tomorrow,
                                               "due_time": time(10, 30), "duration_minutes": 30})
        self.budget = services.create_private_task(self.md, {"title": "Budget draft", "kind": Kind.TASK, "due_date": self.tomorrow,
                                                             "duration_minutes": 30})

    def _offered(self):
        d = quick.answer(self.md, "kal ki meetings batao")
        self.assertTrue(d["reply_hi"].endswith("कल 11 बजे से 7 बजे तक आप फ्री हैं, उसमें Budget draft कर सकते हैं। "
                                               "आप कहें तो इसे कल 11 बजे के लिए शेड्यूल कर दूँ?"), d["reply_hi"])
        self.assertTrue(d["reply_en"].endswith("Shall I schedule it for 11 AM tomorrow?"), d["reply_en"])
        row = lanes.open_ask(self.md)
        self.assertTrue(suggest.is_offer(row))
        return row

    def _budget(self):
        return PrivateTask.objects.get(id=self.budget.id)

    def test_yes_puts_it_there_once(self):
        row = self._offered()
        d = assistant.build_draft(self.md, "haan")
        self.assertTrue(d["reply_hi"].startswith("हो गया: Budget draft"), d["reply_hi"])
        self.assertEqual(d["lane"], "offer_yes")
        self.assertFalse(d["reply_hi"].endswith("?"))  # no new offer chained onto a yes
        task = self._budget()
        self.assertEqual(tu.to_local(task.due_at).replace(tzinfo=None), tu.combine_local(self.tomorrow, time(11, 0)).replace(tzinfo=None))
        row.refresh_from_db()
        self.assertEqual(row.status, PendingAsk.Status.ANSWERED)
        version = task.version
        assistant.build_draft(self.md, "haan")  # a second yes is not that offer again
        self.assertEqual(self._budget().version, version)

    def test_no_drops_it_and_it_is_not_offered_again_today(self):
        row = self._offered()
        d = assistant.build_draft(self.md, "nahi")
        self.assertEqual(d["reply_hi"], "ठीक है।")
        self.assertIsNone(self._budget().due_at)
        row.refresh_from_db()
        self.assertEqual(row.status, PendingAsk.Status.ANSWERED)
        again = quick.answer(self.md, "kal ki meetings batao")
        self.assertFalse(again["reply_hi"].endswith("?"), again["reply_hi"])
        self.assertIsNone(lanes.open_ask(self.md))

    def test_another_subject_lets_it_lapse(self):
        row = self._offered()
        assistant.build_draft(self.md, "aaj ki meetings batao")
        row.refresh_from_db()
        self.assertNotEqual(row.status, PendingAsk.Status.OPEN)
        assistant.build_draft(self.md, "haan")
        self.assertIsNone(self._budget().due_at)

    def test_an_offer_not_answered_in_time_is_never_carried_out(self):
        row = self._offered()
        PendingAsk.objects.filter(pk=row.pk).update(expires_at=tu.now_local() - timedelta(seconds=1))
        assistant.build_draft(self.md, "haan")
        self.assertIsNone(self._budget().due_at)

    def test_a_slot_taken_meanwhile_is_said_and_nothing_moves(self):
        self._offered()
        services.create_private_task(self.md, {"title": "Board call", "kind": Kind.MEETING, "due_date": self.tomorrow,
                                               "due_time": time(11, 0), "duration_minutes": 30})
        d = assistant.build_draft(self.md, "haan ji")
        self.assertEqual(d["reply_hi"], "11 बजे पर अब Board call है, इसलिए Budget draft जैसा था वैसा रहने दिया।")
        self.assertIsNone(self._budget().due_at)
        self.assertIsNone(lanes.open_ask(self.md))

    def test_work_changed_meanwhile_is_not_touched(self):
        self._offered()
        services.update_private_task(self.md, str(self.budget.id), {"notes": "with the Q3 numbers"}, self.budget.version)
        d = assistant.build_draft(self.md, "ok kar do")
        self.assertEqual(d["reply_hi"], "Budget draft में इस बीच बदलाव हुआ है, इसलिए कुछ नहीं किया।")
        self.assertIsNone(self._budget().due_at)

    def test_the_brains_own_yes_runs_the_same_plan(self):
        """A yes with more words goes to the brain with the offer in front of it; its answer_asked runs the kept plan."""
        self._offered()
        t = act._Turn(self.md, "haan, kar do please abhi", True, None, None, "")  # noqa: SLF001
        act._load_ask(t)  # noqa: SLF001
        self.assertIn("Budget draft", act._ask_text_from_row(t))  # noqa: SLF001 — what the brain is shown: the offer as said
        out = act._answer_asked(t, {"decision": "yes"})  # noqa: SLF001
        self.assertTrue(out.get("done"), out)
        self.assertEqual(tu.to_local(self._budget().due_at).hour, 11)


@override_settings(JARVIS_READER=False, JARVIS_LANES=True, JARVIS_OFFERS=True)
class NudgeFlowTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.mansi = services.team_add(self.md, {"name": "Mansi", "title": "Accountant", "username": "mansi", "password": "mansi1"})
        self.report = SharedTask.objects.create(title="Sales report", assignee_type=SharedTask.Assignee.USER, assignee_user=self.mansi,
                                                origin=SharedTask.Origin.GIVEN, created_by=self.md, due_kind="DATE",
                                                due_date=tu.today_local() - timedelta(days=2))

    def test_yes_sends_her_a_reminder_from_him(self):
        f_tip = quick.offer_tip(ask._Facts(self.md, True), person="Mansi")  # noqa: SLF001
        self.assertIsNotNone(f_tip)
        self.assertEqual(f_tip.hi, "Mansi का काम Sales report 2 दिन से late है। आप कहें तो उन्हें reminder भेज दूँ?")
        suggest.keep_offer(self.md, f_tip.offer, f_tip.hi)
        before = Alert.objects.filter(recipient=self.mansi).count()
        d = assistant.build_draft(self.md, "haan bhej do")
        self.assertEqual(d["reply_hi"], "हो गया, Mansi को reminder भेज दिया।")
        alerts = Alert.objects.filter(recipient=self.mansi)
        self.assertEqual(alerts.count(), before + 1)
        self.assertIn("Sales report", " ".join(a.body for a in alerts))

    def test_no_reminder_for_work_already_done(self):
        f_tip = quick.offer_tip(ask._Facts(self.md, True), person="Mansi")  # noqa: SLF001
        suggest.keep_offer(self.md, f_tip.offer, f_tip.hi)
        SharedTask.objects.filter(pk=self.report.pk).update(status="COMPLETED")
        before = Alert.objects.filter(recipient=self.mansi).count()
        d = assistant.build_draft(self.md, "haan")
        self.assertEqual(d["reply_hi"], "Sales report अब खुला नहीं है, इसलिए कुछ नहीं भेजा।")
        self.assertEqual(Alert.objects.filter(recipient=self.mansi).count(), before)


@override_settings(JARVIS_READER=False, JARVIS_LANES=True, JARVIS_OFFERS=True)
class AfterAnswerTests(BaseCase):
    """The end of other answers: after a change, today's offer; the brain's day answer, kept when it said the offer."""

    def setUp(self):
        super().setUp()
        real = services.get_prefs
        patcher = mock.patch.object(services, "get_prefs", side_effect=lambda u: {**real(u), "weeklyOff": [], "officeStart": "00:00", "officeEnd": "23:59"})
        patcher.start()
        self.addCleanup(patcher.stop)
        # 3 PM today, whatever hour the suite runs: free time is left in the day (the fixture's meeting, put an hour from
        # the real now, would sit in it at 2 PM).
        PrivateTask.objects.filter(id=self.private.id).delete()
        clock = mock.patch("django.utils.timezone.now", return_value=tu.combine_local(tu.today_local(), time(15, 0)).astimezone(dt_timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        services.create_private_task(self.md, {"title": "Vendor list", "kind": Kind.TASK, "due_date": tu.today_local() - timedelta(days=1),
                                               "duration_minutes": 15})

    def _draft(self, **extra):
        return {"action": "answer", "engine": "lane", "speak_text": "हो गया।", "speak_lang": "hi", "reply_hi": "हो गया।",
                "reply_en": "Done.", "spoken_reply": "Done.", "booked": True, **extra}

    def test_after_a_change_the_offer_is_added_and_kept(self):
        d = suggest.after(self.md, self._draft(), True, tu.now_local())
        self.assertTrue(d["speak_text"].startswith("हो गया। "), d["speak_text"])
        self.assertIn("Vendor list", d["speak_text"])
        self.assertTrue(d["speak_text"].endswith("शेड्यूल कर दूँ?"), d["speak_text"])
        self.assertTrue(suggest.is_offer(lanes.open_ask(self.md)))

    def test_never_after_a_question_a_no_change_or_an_answer_to_an_offer(self):
        since = tu.now_local()
        for d in (self._draft(speak_text="कितने बजे रखूँ?"), self._draft(booked=False), self._draft(lane="offer_yes"),
                  self._draft(lane="clash_answer"), self._draft(engine="quick"), self._draft(silent=True), self._draft(action="end")):
            before = d["speak_text"]
            self.assertEqual(suggest.after(self.md, d, True, since)["speak_text"], before)
        self.assertIsNone(lanes.open_ask(self.md))

    def test_not_when_the_turn_already_asked_something(self):
        since = tu.now_local()
        PendingAsk.objects.create(user=self.md, kind=PendingAsk.Kind.CLASH, spoken="x", plan={}, expires_at=tu.now_local() + timedelta(minutes=30))
        d = suggest.after(self.md, self._draft(), True, since)
        self.assertEqual(d["speak_text"], "हो गया।")

    def test_the_brains_day_answer_keeps_the_offer_it_said(self):
        suggest.HANDED.set([])
        day = ask.diary_for_brain(ask._Facts(self.md, True), {"day": tu.today_local().isoformat()})["days"][0]  # noqa: SLF001
        self.assertTrue(day["suggestion_hi"].endswith("आप कहें तो इसे आज सवा 3 बजे के लिए शेड्यूल कर दूँ?"), day["suggestion_hi"])
        said = f"आज 1 मीटिंग है। {day['suggestion_hi']}"
        d = suggest.after(self.md, self._draft(engine="act", booked=False, speak_text=said, reply_hi=said), True, tu.now_local())
        self.assertEqual(d["speak_text"], said)  # nothing added: the brain said it
        self.assertTrue(suggest.is_offer(lanes.open_ask(self.md)))
        # ...and one it did not say is not kept.
        PendingAsk.objects.all().delete()
        suggest.after(self.md, self._draft(engine="act", booked=False, speak_text="आज 1 मीटिंग है।"), True, tu.now_local())
        self.assertIsNone(lanes.open_ask(self.md))
