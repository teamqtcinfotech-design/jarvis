"""The day words (core/dayresolve.py): "kal" / "parso" by the tense of the sentence, weekdays, follow-ups, flips,
the diary's side, the late-night rule, with the clock fixed at Saturday 28 Nov 2026, 19:30 IST."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from core import dayresolve as dr

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 28, 19, 30, tzinfo=IST)   # a Saturday
SAT, SUN, MON, FRI, THU = date(2026, 11, 28), date(2026, 11, 29), date(2026, 11, 30), date(2026, 11, 27), date(2026, 11, 26)


def one(said, **kw):
    out = dr.resolve_day(said, NOW, **kw)
    assert len(out) == 1, out
    return out[0]


class DayWordsTests(SimpleTestCase):
    def test_the_day_words_are_found_longest_first_and_once(self):
        self.assertEqual(dr.day_words("beete hue kal ki meeting kaisi rahi"), [("kal", 1)])
        self.assertEqual([w for w, _r in dr.day_words("kal aur parso dono ki meetings batao")], ["parso", "kal"])
        self.assertEqual(dr.day_words("Monday ko meeting rakho"), [("monday", 100)])
        self.assertEqual(dr.day_words("कल की मीटिंग कितनी देर की है"), [("कल", 1)])
        self.assertEqual(dr.day_words("staff list dikhao"), [])


class TenseTests(SimpleTestCase):
    def test_future_markers_put_kal_ahead(self):
        for said in ("kal ki meeting kaunsi hai", "kal kya hai", "kal 4 baje meeting rakh do", "kal Sharma ji ko call karna hai",
                     "kal ki pehli meeting kab hai", "mujhe kal yaad dilana", "कल की मीटिंग कब है", "कल 4 बजे मीटिंग रखो", "kal kitni meetings hain"):
            r = one(said)
            self.assertEqual((r.date, r.direction, r.basis), (SUN, "future", "tense:future"), said)

    def test_past_markers_put_kal_behind(self):
        for said in ("kal ki meeting kaisi rahi", "kal kya hua tha", "kal jo meeting thi uske notes", "kal Sharma ji se baat hui thi",
                     "kal kitni meetings hui", "कल की मीटिंग कैसी रही", "कल क्या हुआ था", "kal maine kya kiya"):
            r = one(said)
            self.assertEqual((r.date, r.direction, r.basis), (FRI, "past", "tense:past"), said)

    def test_explicit_words_win_over_the_rest(self):
        self.assertEqual(one("beete hue kal ki meetings batao").date, FRI)
        self.assertEqual(one("pichhle kal kya tha").date, FRI)
        self.assertEqual(one("aane wale kal ki meetings batao").date, SUN)
        self.assertEqual(one("agle kal kya hai").date, SUN)
        self.assertEqual(one("बीते हुए कल की मीटिंग बताओ").date, FRI)
        self.assertEqual(one("आने वाले कल का schedule").date, SUN)
        self.assertEqual(one("yesterday ki meeting").date, FRI)
        self.assertEqual(one("tomorrow ki meeting").date, SUN)
        self.assertEqual(one("day after tomorrow ka plan").date, date(2026, 11, 30))

    def test_parso_and_narso_reach_two_and_three_days(self):
        self.assertEqual(one("parso 4 baje dentist yaad dilana").date, MON)
        self.assertEqual(one("parso ki meeting kaisi rahi").date, THU)
        self.assertEqual(one("परसों क्या है").date, MON)
        self.assertEqual(one("narso ki meeting rakh do").date, date(2026, 12, 1))
        self.assertEqual(one("narso kya hua tha").date, date(2026, 11, 25))

    def test_a_change_to_the_diary_is_always_ahead(self):
        for said in ("kal wali meeting", "kal Sharma ji", "kal"):
            self.assertEqual(one(said, is_write=True).date, SUN, said)
        self.assertEqual(one("kal", is_write=True).basis, "write")

    def test_both_markers_the_first_one_carries_the_question(self):
        self.assertEqual(one("kal jo meeting thi wo kab hai").direction, "past")
        self.assertEqual(one("kal ki meeting hai ya thi").direction, "future")


class FollowUpTests(SimpleTestCase):
    def test_a_short_follow_up_keeps_the_last_direction(self):
        prev = one("kal ki meetings kaisi rahi")
        r = one("aur parso?", prev=prev)
        self.assertEqual((r.date, r.basis), (THU, "follow_up"))
        prev = one("kal ki meetings kya hain")
        self.assertEqual(one("aur parso", prev=prev).date, MON)

    def test_a_correction_flips_the_last_direction(self):
        prev = one("kal ki meetings batao")  # ahead by default
        self.assertEqual(prev.date, SUN)
        r = one("nahi, beeta hua kal", prev=prev)
        self.assertEqual((r.date, r.basis), (FRI, "flip"))
        prev = one("kal ki meeting kaisi rahi")
        self.assertEqual(one("nahi nahi, aane wala kal", prev=prev).date, SUN)
        self.assertEqual(one("नहीं, बीता हुआ कल", prev=prev).date, FRI)

    def test_a_long_sentence_does_not_inherit(self):
        prev = one("kal ki meetings kaisi rahi")
        r = one("kal ki meetings dikhao please, saari", prev=prev)
        self.assertEqual(r.basis, "default")  # nothing in it says past or future: ahead


class UnknownTenseTests(SimpleTestCase):
    def test_with_nothing_said_the_side_with_items_wins_else_ahead(self):
        self.assertEqual(one("kal ki meetings batao").date, SUN)
        self.assertEqual(one("kal ki meetings batao").basis, "default")
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: d == FRI).date, FRI)
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: d == FRI).basis, "items")
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: d == SUN).date, SUN)
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: True).date, SUN)   # both: ahead
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: False).date, SUN)  # neither: ahead

    def test_a_question_with_no_tense_asks_about_the_plan_ahead_before_the_diary_is_consulted(self):
        # 10 Dec 2026: "kal pehli meeting kiske saath" (the phone dropped the "hai") went to yesterday because only
        # yesterday had items; a question with no tense marker is about what is planned, so it looks ahead.
        for said in ("kal pehli meeting kiske saath", "kal kitni meetings", "kal kya kya", "कल पहली मीटिंग किसके साथ"):
            r = one(said, has_items=lambda d: d == FRI)
            self.assertEqual((r.date, r.basis), (SUN, "question"), said)
        self.assertEqual(one("kal ki meetings batao", has_items=lambda d: d == FRI).date, FRI)  # no question word: the diary's side still decides
        self.assertEqual(one("kal pehli meeting kiske sath h", has_items=lambda d: d == FRI).basis, "tense:future")  # "h" is how the phone writes "hai"
        self.assertEqual(one("kal kiske saath meeting thi").date, FRI)  # a tense marker still wins over the question word

    def test_aaj_is_today_and_needs_no_date_in_the_reply(self):
        r = one("aaj kya hai")
        self.assertEqual((r.date, r.direction, r.say_date), (SAT, "today", False))
        self.assertEqual(one("आज की मीटिंग").date, SAT)


class WeekdayAndNightTests(SimpleTestCase):
    def test_a_weekday_goes_ahead_or_behind_by_the_tense(self):
        self.assertEqual(one("Monday ko meeting rakh do").date, MON)
        self.assertEqual(one("Monday ki meeting kaisi rahi").date, date(2026, 11, 23))
        self.assertEqual(one("Saturday ko kya hai").date, SAT)                 # today, still ahead
        self.assertEqual(one("Saturday ko kya hua tha").date, date(2026, 11, 21))
        self.assertEqual(one("somvar ko call rakho").date, MON)
        self.assertEqual(one("शुक्रवार को क्या हुआ").date, FRI)
        self.assertEqual(one("Friday ko meeting hai").date, date(2026, 12, 4))

    def test_late_at_night_kal_ahead_is_the_day_dawning(self):
        night = datetime(2026, 11, 29, 1, 0, tzinfo=IST)  # Sunday 01:00
        r = dr.resolve_day("kal ki pehli meeting kab hai", night)[0]
        self.assertEqual((r.date, r.basis), (date(2026, 11, 29), "late_night"))
        r = dr.resolve_day("kal ki meeting kaisi rahi", night)[0]
        self.assertEqual(r.date, date(2026, 11, 28))
        r = dr.resolve_day("parso kya hai", night)[0]
        self.assertEqual(r.date, date(2026, 12, 1))

    def test_two_day_words_in_one_sentence(self):
        out = dr.resolve_day("kal aur parso ki meetings batao", NOW)
        self.assertEqual({r.word: r.date for r in out}, {"parso": MON, "kal": SUN})


class ReplyNamesTheDayTests(SimpleTestCase):
    def test_the_reply_names_the_resolved_day(self):
        r = one("kal ki meetings batao")
        self.assertTrue(dr.names_the_day("Kal, 29 November ko 2 meetings hain.", r))
        self.assertTrue(dr.names_the_day("Sunday ko 2 meetings hain.", r))
        self.assertTrue(dr.names_the_day("रविवार को 2 मीटिंग हैं।", r))
        self.assertFalse(dr.names_the_day("2 meetings hain.", r))
        past = one("kal ki meeting kaisi rahi")
        self.assertTrue(dr.names_the_day("Friday ki 3 meetings hui thi.", past))
        self.assertFalse(dr.names_the_day("3 meetings hui thi.", past))
        self.assertTrue(dr.names_the_day("Aaj 2 meetings hain.", one("aaj kya hai")))
