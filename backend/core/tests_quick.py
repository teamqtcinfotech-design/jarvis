"""The clock questions answered without the brain (core/quick.py): which sentences count, and which must not; and since
1 Dec 2026 the lookups it answers the same way (a number, the staff count, a day's counts, the next meeting, free time)."""
from datetime import datetime, time, timedelta
from unittest import mock

from django.test import TestCase

from . import ask, quick, services
from . import timeutils as tu
from .models import BrainRefs, BrainThread, Kind, Status, User
from .tests import BaseCase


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
        self.assertEqual(quick.lines_for("time", at), ("It is 3:12 pm.", "अभी 3 बजकर 12 मिनट हुए हैं।"))
        self.assertEqual(quick.lines_for("time", datetime(2026, 11, 30, 10, 30))[1], "अभी साढ़े 10 बजे हैं।")
        # His ask, 10 Dec 2026: the quarter hours as people say them, never "11:25 बजे" or "25 बजे".
        from core import timeutils as tu  # noqa: PLC0415
        said = [tu.fmt_time_hi(datetime(2026, 12, 11, h, m)) for h, m in ((10, 0), (11, 15), (10, 30), (13, 30), (14, 30), (11, 45), (0, 45), (11, 25))]
        self.assertEqual(said, ["10 बजे", "सवा 11 बजे", "साढ़े 10 बजे", "डेढ़ बजे", "ढाई बजे", "पौने 12 बजे", "पौने 1 बजे", "11 बजकर 25 मिनट"])

    def test_the_draft_speaks_his_language(self):
        md = User.objects.create_user(username="md_q", password="x", role=User.Role.MD)
        with mock.patch.object(quick.organise, "language_of", return_value="hi"):
            d = quick.answer(md, "aaj kya din hai")
        self.assertEqual(d["engine"], "quick")
        self.assertEqual(d["speak_lang"], "hi")
        self.assertTrue(d["speak_text"].startswith("आज "))
        self.assertTrue(d["card_done"])
        self.assertIsNone(d["view"])
        self.assertIsNone(quick.answer(md, "aaj Sharma ji se kya baat hui"))


class LaneShapeTests(TestCase):
    """The lanes of 3 Dec 2026, by shape alone."""

    def test_the_shapes(self):
        for text, shape in (("aaj ki meetings batao", "day_list"), ("kal kya hai", "day_list"), ("आज की मीटिंग बताओ", "day_list"),
                            ("ठीक है मेरी आज की मीटिंग बताओ", "day_list"), ("aaj ke task", "day_list"), ("what are my meetings today", "day_list"),
                            ("kal ka schedule kya hai", "day_list"), ("Mansi ke task kya hain", "person_items"), ("Nikki ka kaam pending", "person_items"),
                            ("what is pending with Nikki", "person_items"), ("koi update hai", "latest"), ("latest update batao", "latest"),
                            ("kya aaya hai", "latest"), ("naya kya hai", "latest"), ("any updates", "latest"),
                            ("aaj kitni meetings hain", "count"), ("agli meeting kab hai", "next")):
            self.assertEqual(quick.shape_of(text), shape, text)
        for text in ("mere task kya hain", "Sharma ji ke saath kitni meetings", "uske task kya hain", "kal Sharma ji ki meeting hai kya",
                     "update kar do kal ki meeting", "Mansi ko task bhejo"):
            self.assertEqual(quick.shape_of(text), "", text)


class LookupShapeTests(TestCase):
    """Which sentences the lookups answer, and which stay the brain's (anything with a word more in it)."""

    def test_the_shapes(self):
        for said, shape in (("Aakash ka number kya hai", "number"), ("आकाश का नंबर क्या है", "number"), ("Aakash ka number batao", "number"),
                            ("mujhe Aakash ka number do", "number"), ("what is Aakash's number", "number"), ("Aakash's number", "number"),
                            ("number of Mehta ji", "number"), ("Rahul Mehta ka phone number", "number"),
                            ("mere staff mein kitne log hain", "staff"), ("staff mein kitne log hain", "staff"), ("kitne staff hain", "staff"),
                            ("how many people in my staff", "staff"), ("मेरे स्टाफ में कितने लोग हैं", "staff"), ("team kitni hai", "staff"),
                            ("aaj kitni meetings hain", "count"), ("kal kitne task hain", "count"), ("आज कितनी मीटिंग हैं", "count"),
                            ("aaj meetings kitni hain", "count"), ("how many meetings today", "count"), ("how many calls do I have tomorrow", "count"),
                            ("agli meeting kab hai", "next"), ("next meeting", "next"), ("meri agli meeting kaunsi hai", "next"),
                            ("अगली मीटिंग कब है", "next"), ("agla kya hai", "next"), ("what's my next meeting", "next"),
                            ("main abhi free hoon?", "free_now"), ("kya main abhi free hoon", "free_now"), ("am I free now", "free_now"),
                            ("अभी मैं फ्री हूँ", "free_now"), ("abhi free hoon kya", "free_now"),
                            ("aaj main kab free hoon", "free_day"), ("aaj kab free hoon", "free_day"), ("when am I free today", "free_day"),
                            ("kal ka free time kya hai", "free_day"), ("आज कब फ्री हूँ", "free_day")):
            self.assertEqual(quick.shape_of(said), shape, said)
        for said in ("uska number kya hai", "iska number do", "office ka number", "mera number kya hai", "Sharma ji ke saath kitni meetings hain",
                     "aaj kitni meetings hain Nikki ke saath", "iske baad kya hai", "uske baad wali meeting kab hai", "agli meeting cancel kar do",
                     "kal 4 baje meeting rakh do", "Aakash ka number 98765 43210 hai", "staff list dikhao",
                     "Nikki ke paas kitne kaam hain", "main kal free hoon kya 4 baje", "pichhle hafte kitni meetings thi", ""):
            self.assertEqual(quick.shape_of(said), "", said)


class LookupAnswerTests(BaseCase):
    """The answers on fixtures: the same facts the brain's lookups give, in his language, and the thread knows of them."""

    def test_a_contacts_number_in_either_script(self):
        services.add_contact(self.md, "Aakash", "designer", "70561 23456")
        services.add_contact(self.md, "Mehta ji", "Tour & Travels")
        d = quick.answer(self.md, "आकाश का नंबर क्या है")
        self.assertEqual((d["engine"], d["speak_lang"], d["speak_text"]), ("quick", "hi", "Aakash का नंबर +91 70561 23456 है।"))
        d = quick.answer(self.md, "what is Aakash's number")
        self.assertEqual((d["speak_lang"], d["speak_text"]), ("en", "Aakash's number is +91 70561 23456."))
        self.assertEqual(quick.answer(self.md, "Mehta ji ka number kya hai")["reply_hi"], "Mehta ji का नंबर सेव नहीं है।")
        # The thread knows what was asked and answered, as if the brain had said it.
        row = BrainThread.objects.get(user=self.md, day=tu.today_local())
        self.assertEqual(row.turns, 3)
        self.assertIn("70561 23456", row.messages_json)
        self.assertIn("<said>what is Aakash's number</said>", row.messages_json)
        # A stranger, a pronoun, two people fitting the name: the brain's, with the thread in front of it.
        self.assertIsNone(quick.answer(self.md, "Zubin ka number kya hai"))
        self.assertIsNone(quick.answer(self.md, "uska number kya hai"))
        services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        services.team_add(self.md, {"name": "Nikki Verma", "title": "Designer", "username": "nikki2", "password": "nikki2"})
        self.assertIsNone(quick.answer(self.md, "Nikki ka number kya hai"))
        # Somebody else's contact is not his.
        self.assertIsNone(quick.answer(self.pa, "Aakash ka number kya hai"))

    def test_the_staff_count_is_the_staff_cards(self):
        n = ask._staff(ask._Facts(self.md, True), {})["count"]  # noqa: SLF001
        self.assertEqual(quick.answer(self.md, "mere staff mein kitne log hain")["speak_text"], f"स्टाफ में {n} लोग हैं।")
        self.assertEqual(quick.answer(self.md, "how many people in my staff")["speak_text"], f"There are {n} people on the staff.")

    def test_a_days_counts_and_the_next_meeting(self):
        tomorrow = tu.today_local() + timedelta(days=1)
        sharma = services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "due_date": tomorrow, "due_time": time(10, 30)})
        services.create_private_task(self.md, {"title": "Meeting with Mehta ji", "kind": Kind.MEETING, "due_date": tomorrow, "due_time": time(16, 0)})
        services.create_private_task(self.md, {"title": "Call the CA", "kind": Kind.CALL, "due_date": tomorrow, "due_time": time(12, 0)})
        self.assertEqual(quick.answer(self.md, "kal kitni meetings hain")["speak_text"], "कल 2 मीटिंग हैं। और 1 कॉल।")
        self.assertEqual(quick.answer(self.md, "how many tasks tomorrow")["speak_text"], "No tasks tomorrow.")
        self.assertEqual(quick.answer(self.md, "kal kitne call hain")["reply_hi"], "कल 1 कॉल है।")
        # Today holds the fixture's personal meeting (an hour from now): counted for him, kept out on a locked phone.
        self.assertEqual(quick.answer(self.md, "aaj kitni meetings hain")["reply_hi"], "आज 1 मीटिंग है।")
        self.assertEqual(quick.answer(self.md, "aaj kitni meetings hain", include_private=False)["reply_hi"], "आज कोई मीटिंग नहीं है।")
        # The next meeting: the personal one today; once it is done, tomorrow's Sharma ji, which becomes the focus.
        d = quick.answer(self.md, "agli meeting kab hai")
        self.assertTrue(d["reply_hi"].startswith(f"{self.private.title}, आज "), d["reply_hi"])
        services.update_private_task(self.md, self.private.id, {"status": Status.COMPLETED}, self.private.version)
        d = quick.answer(self.md, "agli meeting kab hai")
        self.assertEqual(d["reply_hi"], "Meeting with Sharma ji, कल साढ़े 10 बजे।")
        self.assertEqual(d["reply_en"], "Meeting with Sharma ji, tomorrow at 10:30 AM.")
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(sharma.id))
        # His own diary is personal: a locked phone sees none of it.
        self.assertEqual(quick.answer(self.md, "agli meeting kab hai", include_private=False)["reply_hi"], "आगे कोई मीटिंग नहीं है।")

    def test_a_days_list_a_persons_work_and_the_latest_updates(self):
        # The lanes of 3 Dec 2026: what Django can read and say itself never goes to the model.
        tomorrow = tu.today_local() + timedelta(days=1)
        services.create_private_task(self.md, {"title": "Meeting with Sharma ji", "kind": Kind.MEETING, "due_date": tomorrow, "due_time": time(10, 30)})
        services.create_private_task(self.md, {"title": "Meeting with Mehta ji", "kind": Kind.MEETING, "due_date": tomorrow, "due_time": time(16, 0)})
        services.create_private_task(self.md, {"title": "Call the CA", "kind": Kind.CALL, "due_date": tomorrow, "due_time": time(12, 0)})
        # The list first, as it is; free time and what fits may follow it (core/suggest.py, 11 Dec 2026).
        d = quick.answer(self.md, "kal ki meetings batao")
        self.assertEqual(d["engine"], "quick")
        self.assertTrue(d["reply_hi"].startswith("कल 2 मीटिंग हैं: साढ़े 10 बजे Meeting with Sharma ji, 4 बजे Meeting with Mehta ji।"), d["reply_hi"])
        self.assertTrue(d["reply_en"].startswith("2 meetings tomorrow: 10:30 AM Meeting with Sharma ji, 4 PM Meeting with Mehta ji."), d["reply_en"])
        d = quick.answer(self.md, "कल क्या है")
        self.assertTrue(d["reply_hi"].startswith("कल 2 मीटिंग और 1 कॉल हैं: "), d["reply_hi"])
        self.assertIn("12 बजे Call the CA", d["reply_hi"])
        self.assertTrue(quick.answer(self.md, "kal ke task batao")["reply_hi"].startswith("कल कोई काम नहीं है।"))
        self.assertTrue(quick.answer(self.md, "what are my calls tomorrow")["reply_en"].startswith("1 call tomorrow: 12 PM Call the CA."))
        # a person's work: a team member with nothing pending, a stranger for the brain
        services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        self.assertEqual(quick.answer(self.md, "Nikki ke task kya hain")["reply_hi"], "Nikki का कोई काम pending नहीं है।")
        self.assertEqual(quick.answer(self.md, "what is pending with Nikki")["reply_en"], "Nothing is pending with Nikki.")
        self.assertIsNone(quick.answer(self.md, "Zubin ke task kya hain"))
        # the latest updates: counted, never a model round
        d = quick.answer(self.md, "koi update hai")
        self.assertIsNotNone(d)
        self.assertTrue(d["reply_hi"] == "कोई नया अपडेट नहीं है।" or d["reply_hi"][0].isdigit(), d["reply_hi"])
        self.assertIsNotNone(quick.answer(self.md, "latest update batao"))

    def test_free_time_is_read_from_the_diary(self):
        d = quick.answer(self.md, "kal main kab free hoon")
        self.assertIn(d["reply_hi"][:2], ("कल", "कल"))
        self.assertTrue(d["reply_en"].startswith(("Free tomorrow", "Tomorrow is a day off", "No free time tomorrow")), d["reply_en"])
        now = quick.answer(self.md, "main abhi free hoon?")
        if now is not None:  # outside office hours the brain answers
            self.assertTrue(now["reply_en"].startswith(("Yes", "No")), now["reply_en"])
