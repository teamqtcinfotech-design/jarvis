"""What JARVIS adds after a day's list (core/suggest.py, 11 Dec 2026, his ask): free time and what fits in it (not a
word about free time when there is none), today the one thing that needs him (his own late work, a staff member's late
work, requests waiting), never the same line again too soon; and the snooze moment said the way people say it
("10 बजकर 18 मिनट पर", never "10:18 बजे")."""
from datetime import time, timedelta
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from . import ask, quick, services, suggest
from . import timeutils as tu
from .models import Kind
from .tests import BaseCase


def _item(n, title, kind="TASK", priority="NORMAL", due=None, overdue=False, minutes=None, staff=None, status="OPEN"):
    return {"id": str(n), "title": title, "kind": kind, "priority": priority, "status": status, "scope": "shared" if staff else "private",
            "due_date": due.isoformat() if due else None, "due_at": None, "scheduled_start": None, "estimated_minutes": minutes,
            "overdue": overdue, "assignee": {"staff_name": staff} if staff else {}}


class _Facts:
    """The few things suggest.py reads from ask._Facts, set by hand."""

    def __init__(self, now, **dash):
        self.user = SimpleNamespace(pk=4242, is_md=True)
        self.now, self.today = now, now.date()
        self.dash = {"overdue": [], "today": [], "upcoming": [], "anytime": [], "delegated": [], "given_tasks": [], "requests": [], **dash}

    def keep(self, _item):
        return True

    def own(self):
        d = self.dash
        return d["overdue"] + d["today"] + d["upcoming"] + d["anytime"]


class SuggestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = tu.now_local().replace(hour=11, minute=0, second=0, microsecond=0)
        self.today = self.now.date()
        self.tomorrow = self.today + timedelta(days=1)
        self.letter = _item(1, "Appointment letter", priority="HIGH", due=self.today - timedelta(days=1), overdue=True, minutes=30)
        self.gst = _item(2, "GST return", due=self.today - timedelta(days=3), overdue=True, staff="Ajay")

    def test_free_time_tomorrow_with_what_fits(self):
        f = _Facts(self.now, overdue=[self.letter])
        facts = {"off_day": False, "free": [{"from": "11:00", "to": "11:20", "minutes": 20}, {"from": "14:00", "to": "19:00", "minutes": 300}]}
        tip = suggest.for_day(f, self.tomorrow, facts)
        # Another day: the longest window (a 20-minute gap is not free time); only today gets the "needs you" line.
        self.assertEqual(tip.hi, "कल 2 बजे से 7 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं।")
        self.assertEqual(tip.en, "Tomorrow you're free 2 PM to 7 PM, a good time for Appointment letter.")
        self.assertEqual(tip.keys, [])

    def test_no_free_time_means_not_a_word_about_it(self):
        self.assertIsNone(suggest.for_day(_Facts(self.now), self.tomorrow, {"off_day": False, "free": []}))
        self.assertIsNone(suggest.for_day(_Facts(self.now), self.tomorrow, {"off_day": True, "free": [{"from": "10:00", "to": "19:00", "minutes": 540}]}))
        self.assertIsNone(suggest.for_day(_Facts(self.now), self.today, {"off_day": False, "free": []}))
        self.assertIsNone(suggest.for_day(_Facts(self.now), self.today - timedelta(days=1), {"off_day": False, "free": [{"from": "10:00", "to": "19:00", "minutes": 540}]}))

    def test_free_now_today_and_the_staff_work_that_needs_checking(self):
        f = _Facts(self.now, overdue=[self.letter], delegated=[self.gst])
        tip = suggest.for_day(f, self.today, {"off_day": False, "free": [{"from": "11:00", "to": "12:30", "minutes": 90}]})
        # The letter is already named for the free hour, so the second line is the staff work, not the letter again.
        self.assertEqual(tip.hi, "अभी साढ़े 12 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं। "
                                 "Ajay का काम GST return 3 दिन से late है, उनसे एक बार पूछ लेना सही रहेगा।")
        self.assertEqual(tip.en, "You're free now until 12:30 PM, a good time for Appointment letter. "
                                 "Ajay's GST return is 3 days late; worth checking with them.")
        self.assertEqual(tip.keys, ["staff:2"])

    def test_the_one_thing_that_needs_him_is_not_said_again_too_soon(self):
        waiting = [{"state": "PENDING"}, {"state": "PENDING"}, {"state": "DONE"}]
        f = _Facts(self.now, overdue=[self.letter], delegated=[self.gst], requests=waiting)
        lines = []
        for _ in range(4):
            tip = suggest.for_day(f, self.today, {"off_day": False, "free": []})
            lines.append(tip.hi if tip else None)
            suggest.remember(f.user, tip)
        self.assertEqual(lines, ["Appointment letter कल से pending है, इस पर ध्यान देना ज़रूरी है।",
                                 "Ajay का काम GST return 3 दिन से late है, उनसे एक बार पूछ लेना सही रहेगा।",
                                 "2 रिक्वेस्ट आपकी मंज़ूरी का इंतज़ार कर रही हैं।",
                                 None])

    def test_a_meeting_that_passed_is_not_pending_work(self):
        missed = _item(3, "Meeting with Versha", kind="MEETING", priority="URGENT", due=self.today - timedelta(days=2), overdue=True)
        f = _Facts(self.now, overdue=[missed])
        self.assertIsNone(suggest.for_day(f, self.today, {"off_day": False, "free": []}))
        # ...nor is it "fitted" into free time.
        tip = suggest.for_day(f, self.tomorrow, {"off_day": False, "free": [{"from": "10:00", "to": "12:00", "minutes": 120}]})
        self.assertEqual(tip.hi, "कल 10 बजे से 12 बजे तक आप फ्री हैं।")

    def test_work_too_long_for_the_window_is_not_fitted(self):
        big = _item(4, "Annual audit prep", priority="URGENT", due=self.today - timedelta(days=2), overdue=True, minutes=240)
        f = _Facts(self.now, overdue=[big, self.letter])
        tip = suggest.for_day(f, self.tomorrow, {"off_day": False, "free": [{"from": "16:00", "to": "17:00", "minutes": 60}]})
        self.assertEqual(tip.hi, "कल 4 बजे से 5 बजे तक आप फ्री हैं, उसमें Appointment letter कर सकते हैं।")


class SnoozeMomentTests(TestCase):
    def test_the_moment_as_people_say_it(self):
        # His report, 11 Dec 2026: "dus baje 18 baje fir bataunga"; his words: "dus baj ke athara minute".
        today = tu.today_local()
        at = lambda d, h, m: tu.combine_local(d, time(h, m))  # noqa: E731
        self.assertEqual(services.moment_label_hi(at(today, 10, 18)), "10 बजकर 18 मिनट पर")
        self.assertEqual(services.moment_label_hi(at(today, 10, 30)), "साढ़े 10 बजे")
        self.assertEqual(services.moment_label_hi(at(today, 16, 0)), "4 बजे")
        self.assertEqual(services.moment_label_hi(at(today + timedelta(days=1), 10, 2)), "कल 10 बजकर 2 मिनट पर")


class SuggestWiringTests(BaseCase):
    """The day's list and the brain's diary carry the same lines (no weekly off in the way, whatever day the suite runs)."""

    def _no_weekly_off(self):
        real = services.get_prefs
        return mock.patch.object(services, "get_prefs", side_effect=lambda u: {**real(u), "weeklyOff": []})

    def test_the_days_list_then_free_time(self):
        tomorrow = tu.today_local() + timedelta(days=1)
        services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "due_date": tomorrow,
                                               "due_time": time(10, 30), "duration_minutes": 30})
        with self._no_weekly_off():
            d = quick.answer(self.md, "kal ki meetings batao")
            # Office 10 to 7, the meeting 10:30 to 11: the longest free stretch is 11 to 7, in his own clock.
            self.assertTrue(d["reply_hi"].startswith("कल 1 मीटिंग है: साढ़े 10 बजे Meeting with Sharma ji। कल 11 बजे से 7 बजे तक आप फ्री हैं"),
                            d["reply_hi"])
            self.assertIn("Tomorrow you're free 11 AM to 7 PM", d["reply_en"])
            day = ask.diary_for_brain(ask._Facts(self.md, True), {"day": tomorrow.isoformat()})["days"][0]  # noqa: SLF001
            self.assertIn("कल 11 बजे से 7 बजे तक आप फ्री हैं", day["suggestion_hi"])

    def test_the_free_windows_are_in_local_time(self):
        """The busy spans come from the database in UTC; the windows are said in his clock (11 Dec 2026: a meeting at
        11:15 made the window "free until पौने 6", 05:45 UTC)."""
        tomorrow = tu.today_local() + timedelta(days=1)
        services.create_private_task(self.md, {"title": "Meeting with Mehta ji", "kind": Kind.MEETING, "due_date": tomorrow,
                                               "due_time": time(11, 15), "duration_minutes": 45})
        with self._no_weekly_off():
            day = ask._diary(ask._Facts(self.md, True), {"day": tomorrow.isoformat()})["days"][0]  # noqa: SLF001
        self.assertEqual([(w["from"], w["to"], w["minutes"]) for w in day["free"]],
                         [("10:00", "11:15", 75), ("12:00", "19:00", 420)])
