"""The order lanes (core/orders.py, 3 Dec 2026): the common orders done by the engine's own forms, no model; anything
uncertain steps aside for the brain with nothing written."""
from datetime import time, timedelta
from unittest import mock

from django.test import SimpleTestCase, override_settings

from core import orders, services
from core import timeutils as tu
from core.models import BrainRefs, BrainThread, Contact, Kind, PrivateTask, SharedTask, WhatsAppMessage
from core.tests import BaseCase, _workday

ON = dict(WATIPRO_BASE_URL="https://biz.watipro.in/api", WATIPRO_INSTANCE_ID="inst-1", WATIPRO_ACCESS_TOKEN="tok-secret-xyz",
          JARVIS_WHATSAPP_ENABLED=True)
SENT_OK = {"status": "success", "message": {"key": {"id": "WA-123"}}}


class ShapeTests(SimpleTestCase):
    """The shapes alone: which form a sentence becomes, and what is left to the brain."""

    def test_the_time_words_are_split_from_the_rest(self):
        self.assertEqual(orders.split_when("kal subah mere office aane"), ("kal subah", "mere office aane"))
        self.assertEqual(orders.split_when("5 baje Sharma ji ko call karne ka"), ("5 baje", "Sharma ji ko call"))
        self.assertEqual(orders.split_when("GST return file"), ("", "GST return file"))
        self.assertEqual(orders.split_when("कल 10 बजे"), ("कल 10 बजे", ""))
        self.assertEqual(orders.split_when("Monday ko report"), ("Monday ko", "report"))

    def test_work_for_people(self):
        name, form = orders.read("Nikki ko kal subah mere office aane ka task do")
        self.assertEqual((name, form["items"][0]["to"], form["items"][0]["what"], form["items"][0]["when_words"]), ("give_work", "Nikki", "mere office aane", "kal subah"))
        name, form = orders.read("Nikki, Gauri, Mansi aur Kajal ko kal subah office aane ka task do")
        self.assertEqual((name, form["items"][0]["to"]), ("give_work", "Nikki, Gauri, Mansi, Kajal"))
        name, form = orders.read("Nikki ko task do ki report aaj hi bhej de")
        self.assertEqual((name, form["items"][0]["what"], form["items"][0]["when_words"]), ("give_work", "report hi bhej de", "aaj"))
        name, form = orders.read("ठीक है, Nikki ko kal tak GST return file karne ka kaam do")
        self.assertEqual((name, form["items"][0]["what"], form["items"][0]["when_words"]), ("give_work", "GST return file", "kal tak"))
        name, form = orders.read("निक्की को कल सुबह ऑफिस आने का टास्क दो")
        self.assertEqual((name, form["items"][0]["to"], form["items"][0]["when_words"]), ("give_work", "निक्की", "कल सुबह"))

    def test_reminders_meetings_whatsapp_and_contacts(self):
        name, form = orders.read("mujhe 5 baje Sharma ji ko call karne ka yaad dilana")
        self.assertEqual((name, form["what"], form["when_words"]), ("remind_me", "Sharma ji ko call", "5 baje"))
        name, form = orders.read("kal subah report ka reminder laga do")
        self.assertEqual((name, form["what"], form["when_words"]), ("remind_me", "report", "kal subah"))
        name, form = orders.read("remind me at 4 pm to call the bank")
        self.assertEqual((name, form["when_words"]), ("remind_me", "4 pm"))
        name, form = orders.read("Nikki ko WhatsApp karo ki kal 10 baje aa jana")
        self.assertEqual((name, form["to"], form["text"], form["when_words"]), ("send_whatsapp", "Nikki", "kal 10 baje aa jana", ""))
        name, form = orders.read("kal subah 9 baje Nikki ko WhatsApp karna ki report bhej de")
        self.assertEqual((name, form["to"], form["when_words"], form["text"]), ("send_whatsapp", "Nikki", "kal subah 9 baje", "report bhej de"))
        name, form = orders.read("Aakash ka number 98765 43210 hai")
        self.assertEqual((name, form["name"], form["phone"]), ("save_contact", "Aakash", "9876543210"))
        name, form = orders.read("ye number 98765 43210 Aakash ke naam se save kar do")
        self.assertEqual((name, form["name"], form["phone"]), ("save_contact", "Aakash", "9876543210"))

    def test_his_phones_spellings_and_shapes(self):
        # 10 Dec 2026, his phone: every one of these went to the model for ten seconds.
        with mock.patch("core.services.find_people", return_value={"people": []}):  # no database here: the person is named, not resolved
            name, form = orders.read("Okay kl subah 10 bje ki mansi k saath meeting schedule kro")
            self.assertEqual((name, form["when_words"], form["people"]), ("set_meeting", "kal subah 10 baje", ["mansi"]))
            name, form = orders.read("Aakash k saath meeting schedule kro kal 10 bje")
            self.assertEqual((name, form["when_words"], form["people"]), ("set_meeting", "kal 10 baje", ["Aakash"]))
            self.assertIsNone(orders.read("Aakash ke saath meeting schedule karo office mein"))  # not time words after the verb: the brain's
        name, form = orders.read("7404119892 is number pr watsapp kro hi")
        self.assertEqual((name, form["to"], form["text"]), ("send_whatsapp", "7404119892", "hi"))
        name, form = orders.read("Aakash k pass hi ka whatsap bhrjo")
        self.assertEqual((name, form["to"], form["text"]), ("send_whatsapp", "Aakash", "hi"))
        name, form = orders.read("Aakash ko watsapp bhej hi abhi")
        self.assertEqual((name, form["to"], form["text"]), ("send_whatsapp", "Aakash", "hi"))
        name, form = orders.read('Send whatsapp to Aakash: "hi"')
        self.assertEqual((name, form["to"], form["text"]), ("send_whatsapp", "Aakash", "hi"))
        name, form = orders.read("Ok mansi ko kl subah 12:30 bje aane ka task behjo")
        self.assertEqual((name, form["items"][0]["to"], form["items"][0]["when_words"], form["items"][0]["what"]), ("give_work", "mansi", "kal subah 12:30 baje", "aane"))
        # An acronym and an initial are never "read": "PR" stays PR, "K" stays K.
        from core import hinglish
        self.assertEqual(hinglish.normalise("PR ko kl msg kro, R K Sharma k saath"), "PR ko kal message karo, R K Sharma ke saath")

    def test_what_stays_with_the_brain(self):
        for text in ("Nikki ko task do", "usko kal subah office aane ka task do", "Nikki ko report ka task do aur Mansi ko call karo",
                     "mujhe report ka yaad dilana", "kal meeting rakh do", "Sharma ji ke saath meeting rakh do",
                     "Nikki aur Mansi ko WhatsApp karo ki aa jao", "Nikki ko bolo ki report bhej de", "aaj kya hai", "Aakash ka number kya hai",
                     "kal subah Sharma ji ke saath office mein meeting rakh do", "Nikki ko task do ki report bhej de aur Mansi ko bhi"):
            self.assertIsNone(orders.read(text), text)


class LaneTests(BaseCase):
    """The lanes on fixtures: the engine does the work, the thread and the focus know of it, the brain is never asked."""

    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})

    def test_work_for_a_team_member_is_given_at_once(self):
        d = orders.try_order(self.md, "Nikki ko kal tak GST return file karne ka kaam do")
        self.assertIsNotNone(d)
        self.assertEqual((d["engine"], d["booked"]), ("lane", True))
        self.assertIn("Nikki", d["spoken_reply"])
        task = SharedTask.objects.get(assignee_user=self.nikki)
        self.assertEqual(task.title, "GST return file")
        self.assertEqual(task.due_date, tu.today_local() + timedelta(days=1))
        # the thread knows, and the task is the focus ("usko cancel kar do" next means it)
        row = BrainThread.objects.get(user=self.md, day=tu.today_local())
        self.assertIn("GST return file", row.messages_json)
        self.assertEqual(BrainRefs.objects.get(user=self.md).focus["id"], str(task.id))

    def test_an_unknown_person_steps_aside_with_nothing_written(self):
        self.assertIsNone(orders.try_order(self.md, "Zubin ko kal subah office aane ka task do"))
        self.assertFalse(SharedTask.objects.exists())

    def test_a_reminder_and_an_outside_meeting(self):
        d = orders.try_order(self.md, "mujhe kal 5 baje Sharma ji ko call karne ka yaad dilana")
        self.assertIsNotNone(d)
        self.assertTrue(d["booked"] or d.get("reminder_saved") or d.get("saved_now"), d)
        self.assertTrue(d["spoken_reply"] or d["reply_hi"], d)
        day = _workday(2)
        d = orders.try_order(self.md, f"{day:%A} 10 baje Mehta ji ke saath meeting rakh do")
        self.assertIsNotNone(d)
        meeting = PrivateTask.objects.get(owner=self.md, kind=Kind.MEETING, due_date=day)
        at = getattr(meeting, "scheduled_start", None) or getattr(meeting, "due_at", None)
        self.assertEqual((tu.to_local(at).time(), meeting.title), (time(10, 0), "Meeting with Mehta ji"))
        # the same slot again: a clash is the brain's to talk about, nothing written
        self.assertIsNone(orders.try_order(self.md, f"{day:%A} 10 baje Verma ji ke saath meeting rakh do"))
        self.assertEqual(PrivateTask.objects.filter(owner=self.md, kind=Kind.MEETING, due_date=day).count(), 1)

    @override_settings(**ON)
    def test_a_whatsapp_now_and_one_held_for_its_moment_and_a_contact_saved(self):
        self.nikki.phone = "+919876543210"
        self.nikki.save(update_fields=["phone"])
        with mock.patch("core.whatsapp._request", return_value=SENT_OK):
            d = orders.try_order(self.md, "Nikki ko WhatsApp karo ki kal 10 baje aa jana")
        self.assertEqual((d["spoken_reply"], d["reply_hi"], d["booked"]), ("Sent to Nikki on WhatsApp.", "Nikki को WhatsApp भेज दिया।", True))
        self.assertEqual(WhatsAppMessage.objects.get().status, "SENT")
        with mock.patch("core.whatsapp._request") as req:
            d = orders.try_order(self.md, "kal subah 9 baje Nikki ko WhatsApp karna ki report bhej de")
        req.assert_not_called()
        self.assertEqual(d["reply_hi"], "Nikki को कल 9 बजे WhatsApp भेज दूँगा।")
        self.assertEqual(WhatsAppMessage.objects.filter(status="QUEUED").count(), 1)
        d = orders.try_order(self.md, "Aakash ka number 98765 43210 hai")
        self.assertIsNotNone(d)
        self.assertTrue(Contact.objects.filter(owner=self.md).exists())
        self.assertIsNone(orders.try_order(self.md, "Zubin ko WhatsApp karo ki aa jao"))  # no number known: the brain asks for it
