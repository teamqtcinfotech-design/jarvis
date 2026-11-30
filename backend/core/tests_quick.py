"""The clock questions answered without the brain (core/quick.py): which sentences count, and which must not."""
from datetime import datetime
from unittest import mock

from django.test import TestCase

from . import quick
from .models import User


class ShapeTests(TestCase):
    def test_the_date_in_his_words(self):
        for said in ("aaj kya tarikh hai", "Aaj kya tareekh hai?", "आज क्या तारीख़ है", "आज तारीख क्या है?", "tarikh kya hai",
                     "what's the date today", "What is the date?", "Jarvis, aaj kya date hai", "aaj ki date batao", "date kya hai sir"):
            self.assertEqual(quick.kind_of(said), "date", said)

    def test_the_day_in_his_words(self):
        for said in ("aaj kya din hai", "aaj kaun sa din hai?", "आज कौन सा दिन है", "what day is it", "What day is today?",
                     "aaj konsa vaar hai", "आज कौनसा वार है"):
            self.assertEqual(quick.kind_of(said), "day", said)

    def test_the_time_in_his_words(self):
        for said in ("time kya hua", "Time kya hua hai?", "kitne baje hain", "abhi kitne baje hain", "what time is it",
                     "What's the time now?", "समय क्या हुआ", "अभी कितने बजे हैं", "time?"):
            self.assertEqual(quick.kind_of(said), "time", said)

    def test_anything_more_than_the_question_goes_to_the_brain(self):
        for said in ("aaj kya hai", "aaj din mein kya hai", "meeting kitne baje hai", "sharma ji ki meeting kitne baje hai",
                     "aaj ka din kaisa hai", "kal kya tarikh hai", "25 tarikh ko meeting rakh do", "aaj ke tasks batao",
                     "time hai kya aaj meeting ke liye", "aaj kitne kaam hain", "what day is the board meeting",
                     "time nikal ke sharma ji ko call karo", ""):
            self.assertEqual(quick.kind_of(said), "", said)


class LineTests(TestCase):
    def test_the_lines(self):
        at = datetime(2026, 11, 30, 15, 12)
        self.assertEqual(quick.lines_for("date", at), ("Today is Monday, 30 November 2026.", "आज 30 नवंबर 2026, सोमवार है।"))
        self.assertEqual(quick.lines_for("day", at), ("Today is Monday.", "आज सोमवार है।"))
        self.assertEqual(quick.lines_for("time", at), ("It is 3:12 pm.", "अभी 3:12 बजे हैं।"))
        self.assertEqual(quick.lines_for("time", datetime(2026, 11, 30, 10, 30))[1], "अभी साढ़े 10 बजे हैं।")

    def test_the_draft_speaks_his_language(self):
        md = User.objects.create_user(username="md_q", password="x", role=User.Role.MD)
        with mock.patch.object(quick.organise, "language_of", return_value="hi"):
            d = quick.answer(md, "aaj kya din hai")
        self.assertEqual(d["engine"], "quick")
        self.assertEqual(d["speak_lang"], "hi")
        self.assertTrue(d["speak_text"].startswith("आज "))
        self.assertTrue(d["card_done"])
        self.assertIsNone(d["view"])
        self.assertIsNone(quick.answer(md, "aaj kya hai"))
