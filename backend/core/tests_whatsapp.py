"""WhatsApp texts (28 Nov 2026, core/whatsapp.py) against a double of the watipro.in API: a text sent at once, one
held for its moment and sent by the worker's call (never before), a 503 tried again and then through, a 403 failed
for good with the API's words, the numbers JARVIS knows (a team member's phone; staff and contacts have none), the
brain's tool through the act path, undo, the check command, and the whole thing off until configured."""
import io
import json
from datetime import timedelta
from unittest import mock

import requests
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.utils import timezone

from core import act, actions, services, whatsapp
from core import timeutils as tu
from core.models import StaffMember, WhatsAppMessage
from core.tests import BaseCase
from core.tests_act import _FakeModel

ON = dict(WATIPRO_BASE_URL="https://biz.watipro.in/api", WATIPRO_INSTANCE_ID="inst-1", WATIPRO_ACCESS_TOKEN="tok-secret-xyz",
          JARVIS_WHATSAPP_ENABLED=True)
SENT_OK = {"status": "success", "message": {"key": {"id": "WA-123"}}}
NIKKI = "919876543210"


class _Reply:
    def __init__(self, status: int, body):
        self.status_code, self._body = status, body
        self.content = json.dumps(body).encode()

    def json(self):
        return self._body


@override_settings(**ON)
class WhatsAppTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        self.nikki.phone = "+91 98765 43210"
        self.nikki.save(update_fields=["phone"])

    # ------------------------------------------------------------------ switched on?
    def test_off_until_the_instance_and_the_token_are_both_set(self):
        self.assertTrue(whatsapp.configured() and whatsapp.enabled())
        with override_settings(WATIPRO_ACCESS_TOKEN=""):
            self.assertFalse(whatsapp.configured())
            self.assertFalse(whatsapp.enabled())
        with override_settings(WATIPRO_INSTANCE_ID=""):
            self.assertFalse(whatsapp.enabled())
        with override_settings(JARVIS_WHATSAPP_ENABLED=False):
            self.assertTrue(whatsapp.configured())
            self.assertFalse(whatsapp.enabled())
            # Off = nothing goes, not even a message held from before.
            whatsapp.schedule(NIKKI, "Hello", timezone.now() + timedelta(hours=1), user=self.md)
            with mock.patch("core.whatsapp._request") as req:
                self.assertEqual(whatsapp.send_due(now=timezone.now() + timedelta(days=1)), 0)
            req.assert_not_called()

    # ------------------------------------------------------------------ numbers
    def test_numbers_are_read_the_indian_way(self):
        for raw in ("9876543210", "98765 43210", "98765-43210", "+91 98765 43210", "919876543210", "+919876543210", " 91 98765 43210 "):
            self.assertEqual(whatsapp.normalise_number(raw), NIKKI, raw)
        for bad in ("12345", "09876543210", "+44 7700 900123", "98765432101234", "", None, "Nikki"):
            self.assertIsNone(whatsapp.normalise_number(bad), bad)
        self.assertEqual(whatsapp.masked(NIKKI), "********3210")
        self.assertEqual(whatsapp.shown(NIKKI), "+91 98765 43210")

    def test_the_number_comes_from_jarviss_own_data_or_the_speakers_mouth(self):
        self.assertEqual(whatsapp.number_for(self.md, "Nikki"), (NIKKI, "Nikki"))
        self.assertEqual(whatsapp.number_for(self.md, "accountant"), (NIKKI, "Nikki"))        # by job
        self.assertEqual(whatsapp.number_for(self.md, "Nikky"), (NIKKI, "Nikki"))             # the microphone's slip
        self.assertEqual(whatsapp.number_for(self.md, "98765 43210 pe"), (NIKKI, ""))        # said outright
        # Priya (the PA) has no phone on the Team page yet: a known person whose number is not known.
        self.assertEqual(whatsapp.number_for(self.md, "Priya"), ("", "Priya"))
        # A staff member of the panel: the phone their directory gives (their note, 28 Nov 2026), or none on record.
        staff = StaffMember.objects.filter(active=True).order_by("name").first()
        self.assertEqual(whatsapp.number_for(self.md, staff.name), ("", f"{staff.name} (staff panel)"))
        staff.phone = "+91 90000 11111"
        staff.save(update_fields=["phone"])
        self.assertEqual(whatsapp.number_for(self.md, staff.name), ("919000011111", f"{staff.name} (staff panel)"))
        # A saved contact is a name and a note, no number.
        services.add_contact(self.md, "Sharma ji", "the CA")
        self.assertEqual(whatsapp.number_for(self.md, "Sharma ji"), ("", "Sharma ji (contact)"))
        # A contact with a number, named in Devanagari by the transcript (1 Dec 2026: "आकाश" never met "Aakash").
        services.add_contact(self.md, "Aakash", "designer", "70561 23456")
        self.assertEqual(whatsapp.number_for(self.md, "आकाश"), ("917056123456", "Aakash (contact)"))
        self.assertEqual(whatsapp.number_for(self.md, "Akash ji"), ("917056123456", "Aakash (contact)"))
        # A stranger.
        self.assertEqual(whatsapp.number_for(self.md, "Zubin"), ("", ""))
        # Two Nikkis: asked, never guessed.
        services.team_add(self.md, {"name": "Nikki Verma", "title": "Designer", "username": "nikki2", "password": "nikki2"})
        with self.assertRaises(services.ServiceError) as caught:
            whatsapp.number_for(self.md, "Nikki")
        self.assertEqual(caught.exception.code, "ambiguous")
        self.assertEqual(len(caught.exception.extra["options"]), 2)

    def test_a_partner_of_the_company_is_found_in_the_panels_report(self):
        # Nobody on the team, in the staff panel or in the contacts: the panel's partners report is asked by name and
        # its Phone column is the number (their note, 28 Nov 2026); two fits ask, a panel away means not known.
        panel = mock.Mock()
        panel.report.return_value = {"records": [{"client_id": "STTU001205", "Name": "Rahul Mehta", "Phone": "+91 91234 56789", "Email": "r@x.in"}]}
        with override_settings(TASKPANEL_MODE="gateway"), mock.patch("core.taskpanel.client.get_client", return_value=panel):
            self.assertEqual(whatsapp.number_for(self.md, "Rahul Mehta"), ("919123456789", "Rahul Mehta (partner)"))
            panel.report.assert_called_with("partners", {"query": "Rahul Mehta", "result_mode": "list", "page": 1})
            panel.report.return_value = {"records": [{"Name": "Rahul Mehta"}, {"Name": "Rahul Mehra"}]}
            with self.assertRaises(services.ServiceError) as caught:
                whatsapp.number_for(self.md, "Rahul")
            self.assertEqual(caught.exception.code, "ambiguous")
            panel.report.side_effect = RuntimeError("away")
            self.assertEqual(whatsapp.number_for(self.md, "Rahul Mehta"), ("", ""))
        # Not in gateway mode: the report is never asked.
        self.assertEqual(whatsapp.number_for(self.md, "Rahul Mehta"), ("", ""))

    # ------------------------------------------------------------------ sending
    def test_a_text_goes_at_once_and_keeps_the_apis_message_id(self):
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            row = whatsapp.send_now("98765 43210", "Kal 10 baje aa jana", user=self.md, about="Nikki")
        self.assertEqual((row.status, row.api_message_id, row.attempts, row.to_number, row.to_name, row.error),
                         ("SENT", "WA-123", 1, NIKKI, "Nikki", ""))
        self.assertIsNotNone(row.sent_at)
        self.assertIsNone(row.send_at)
        path, params = req.call_args.args
        self.assertEqual(path, "/send")
        self.assertEqual(params, {"number": NIKKI, "type": "text", "message": "Kal 10 baje aa jana", "instance_id": "inst-1",
                                  "access_token": "tok-secret-xyz"})
        # The words are encrypted at rest, like a message's.
        with connection.cursor() as cur:
            cur.execute("SELECT text FROM core_whatsappmessage WHERE id = %s", [str(row.id)])
            stored = cur.fetchone()[0]
        self.assertTrue(stored.startswith("enc1:"))
        self.assertNotIn("Kal 10 baje", stored)
        self.assertEqual(WhatsAppMessage.objects.get(id=row.id).text, "Kal 10 baje aa jana")
        # Nothing to send to, nothing to say: refused before any row is made.
        with self.assertRaises(services.ServiceError):
            whatsapp.send_now("12345", "Hello", user=self.md)
        with self.assertRaises(services.ServiceError):
            whatsapp.send_now(NIKKI, "   ", user=self.md)
        self.assertEqual(WhatsAppMessage.objects.count(), 1)

    def test_a_held_text_waits_for_its_moment_and_goes_once(self):
        at = timezone.now() + timedelta(hours=2)
        row = whatsapp.schedule(NIKKI, "Report bhej do", at, user=self.md, about="Nikki")
        self.assertEqual((row.status, row.attempts, row.send_at), ("QUEUED", 0, at))
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            self.assertEqual(whatsapp.send_due(), 0)
            self.assertEqual(whatsapp.send_due(now=at - timedelta(seconds=1)), 0)
            req.assert_not_called()
            self.assertEqual(whatsapp.send_due(now=at), 1)
            self.assertEqual(whatsapp.send_due(now=at + timedelta(hours=1)), 0)  # never twice
            self.assertEqual(req.call_count, 1)
        row.refresh_from_db()
        self.assertEqual((row.status, row.api_message_id, row.sent_at), ("SENT", "WA-123", at))
        # A moment already past means now.
        with mock.patch("core.whatsapp._request", return_value=SENT_OK):
            past = whatsapp.schedule(NIKKI, "Abhi", timezone.now() - timedelta(minutes=5), user=self.md)
        self.assertEqual(past.status, "SENT")

    def test_two_senders_never_send_one_message_twice(self):
        # 3 Dec 2026: the worker and the server's own sender thread may both find a due row; the claim decides.
        at = timezone.now() + timedelta(minutes=5)
        row = whatsapp.schedule(NIKKI, "Report bhej do", at, user=self.md, about="Nikki")
        stale = WhatsAppMessage.objects.get(id=row.id)  # the other sender's copy, read before the first try
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            whatsapp._attempt(row, at)  # noqa: SLF001
            whatsapp._attempt(stale, at)  # noqa: SLF001
        self.assertEqual(req.call_count, 1)
        self.assertEqual((row.status, row.attempts), ("SENT", 1))
        self.assertEqual((stale.status, stale.attempts), ("SENT", 1))  # refreshed, not sent again
        # The server's sender thread is off in tests (settings), and a held text asks for it.
        self.assertFalse(whatsapp.ensure_sender())
        with mock.patch("core.whatsapp.ensure_sender") as up:
            whatsapp.schedule(NIKKI, "Later", timezone.now() + timedelta(hours=1), user=self.md)
        up.assert_called_once()

    def test_a_503_is_tried_again_a_minute_later_and_three_slips_fail_for_good(self):
        down = whatsapp.WhatsAppError(503, "Engine temporarily unavailable", retryable=True)
        with mock.patch("core.whatsapp._request", side_effect=down):
            row = whatsapp.send_now(NIKKI, "Hello", user=self.md)
        self.assertEqual((row.status, row.attempts, row.error), ("QUEUED", 1, "Engine temporarily unavailable"))
        again = row.send_at
        self.assertAlmostEqual((again - timezone.now()).total_seconds(), 60, delta=5)
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            self.assertEqual(whatsapp.send_due(now=again - timedelta(seconds=5)), 0)   # not before its minute
            req.assert_not_called()
            self.assertEqual(whatsapp.send_due(now=again), 1)
        row.refresh_from_db()
        self.assertEqual((row.status, row.attempts, row.error, row.api_message_id), ("SENT", 2, "", "WA-123"))
        # Three slips in a row: failed, with the API's words kept.
        with mock.patch("core.whatsapp._request", side_effect=down) as req:
            row2 = whatsapp.send_now(NIKKI, "Hello again", user=self.md)
            whatsapp.send_due(now=row2.send_at)
            row2.refresh_from_db()
            self.assertEqual((row2.status, row2.attempts), ("QUEUED", 2))
            whatsapp.send_due(now=row2.send_at)
        row2.refresh_from_db()
        self.assertEqual((row2.status, row2.attempts, row2.error, req.call_count), ("FAILED", 3, "Engine temporarily unavailable", 3))
        with mock.patch("core.whatsapp._request") as req:
            self.assertEqual(whatsapp.send_due(now=timezone.now() + timedelta(days=1)), 0)
        req.assert_not_called()

    def test_a_403_fails_for_good_with_the_apis_words(self):
        with mock.patch("core.whatsapp._request", side_effect=whatsapp.WhatsAppError(403, "Message limit exceeded for your plan")) as req:
            row = whatsapp.send_now(NIKKI, "Hello", user=self.md)
            self.assertEqual((row.status, row.attempts, row.error), ("FAILED", 1, "Message limit exceeded for your plan"))
            self.assertEqual(whatsapp.send_due(now=timezone.now() + timedelta(days=1)), 0)
        self.assertEqual(req.call_count, 1)

    def test_a_text_left_mid_send_by_a_crash_is_picked_up_a_minute_later(self):
        row = WhatsAppMessage.objects.create(created_by=self.md, to_number=NIKKI, text="Hello")  # send_at None, never attempted
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            self.assertEqual(whatsapp.send_due(now=timezone.now() + timedelta(seconds=30)), 0)  # could still be in flight
            self.assertEqual(whatsapp.send_due(now=timezone.now() + timedelta(seconds=61)), 1)
        self.assertEqual(req.call_count, 1)
        row.refresh_from_db()
        self.assertEqual(row.status, "SENT")

    def test_the_wire_maps_the_apis_answers(self):
        params = {"number": NIKKI, "type": "text", "message": "Hi", "instance_id": "inst-1", "access_token": "tok-secret-xyz"}
        with mock.patch("core.whatsapp.requests.post", return_value=_Reply(200, SENT_OK)) as post:
            self.assertEqual(whatsapp._request("/send", params), SENT_OK)  # noqa: SLF001 — the wire itself is under test
        self.assertEqual(post.call_args.args, ("https://biz.watipro.in/api/send",))
        self.assertEqual(post.call_args.kwargs["data"], params)
        self.assertEqual(post.call_args.kwargs["timeout"], 20)
        for status, retryable in ((400, False), (401, False), (403, False), (404, False), (503, True)):
            with mock.patch("core.whatsapp.requests.post", return_value=_Reply(status, {"status": "error", "message": f"no {status}"})):
                with self.assertRaises(whatsapp.WhatsAppError) as caught:
                    whatsapp._request("/send", params)  # noqa: SLF001
            self.assertEqual((caught.exception.status, caught.exception.message, caught.exception.retryable), (status, f"no {status}", retryable))
        # An error said with a 200, and a body that is not JSON.
        with mock.patch("core.whatsapp.requests.post", return_value=_Reply(200, {"status": "error", "message": "Instance not connected"})):
            with self.assertRaises(whatsapp.WhatsAppError) as caught:
                whatsapp._request("/send", params)  # noqa: SLF001
        self.assertEqual((caught.exception.status, caught.exception.retryable), (400, False))
        with mock.patch("core.whatsapp.requests.post", side_effect=requests.ConnectionError("down")):
            with self.assertRaises(whatsapp.WhatsAppError) as caught:
                whatsapp._request("/send", params)  # noqa: SLF001
        self.assertTrue(caught.exception.retryable)
        with mock.patch("core.whatsapp.requests.post", side_effect=requests.Timeout("slow")):
            with self.assertRaises(whatsapp.WhatsAppError) as caught:
                whatsapp._request("/send", params)  # noqa: SLF001
        self.assertTrue(caught.exception.retryable)
        # The message id is found in the usual places; a reply without one still counts as sent.
        self.assertEqual(whatsapp._message_id({"status": "success", "message": "Message sent", "data": {"key": {"id": "K1"}}}), "K1")  # noqa: SLF001
        self.assertEqual(whatsapp._message_id({"status": "success", "message_id": 77}), "77")  # noqa: SLF001
        self.assertEqual(whatsapp._message_id({"status": "success", "message": "Message sent"}), "")  # noqa: SLF001

    # ------------------------------------------------------------------ taking it back
    def test_a_held_text_can_be_taken_back_a_sent_one_cannot(self):
        at = timezone.now() + timedelta(hours=1)
        row = whatsapp.schedule(NIKKI, "Report bhej do", at, user=self.md)
        self.assertFalse(whatsapp.cancel(row.id, self.pa))     # not hers to cancel
        self.assertTrue(whatsapp.cancel(row.id, self.md))
        self.assertFalse(whatsapp.cancel(row.id, self.md))     # already cancelled
        row.refresh_from_db()
        self.assertEqual(row.status, "CANCELLED")
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            self.assertEqual(whatsapp.send_due(now=at), 0)
            req.assert_not_called()
            sent = whatsapp.send_now(NIKKI, "Hello", user=self.md)
        self.assertFalse(whatsapp.cancel(sent.id, self.md))
        self.assertEqual(WhatsAppMessage.objects.get(id=sent.id).status, "SENT")
        # Undo knows the ref type: a held one is cancelled, a sent one is left as it is.
        held = whatsapp.schedule(NIKKI, "Later", at, user=self.md)
        actions.remember_done(self.md, [{"type": "whatsapp", "id": str(held.id)}], "WhatsApp to Nikki")
        out = actions.undo_last(self.md)
        self.assertEqual(out["undone"], 1)
        self.assertEqual(WhatsAppMessage.objects.get(id=held.id).status, "CANCELLED")
        actions.remember_done(self.md, [{"type": "whatsapp", "id": str(sent.id)}], "WhatsApp to Nikki")
        self.assertEqual(actions.undo_last(self.md)["undone"], 0)

    # ------------------------------------------------------------------ the worker and the check command
    def test_the_worker_sends_what_is_due_once_a_cycle_and_survives_a_failure_there(self):
        quiet = [mock.patch(f"core.management.commands.taskpanel_worker.{name}", return_value=value) for name, value in (
            ("reminderpush.run", 0), ("ringing.run", {"rung": 0, "stopped": 0, "given_up": 0}), ("recurrence.run", 0),
            ("followups.run", 0), ("followups.free_time", 0), ("dispatcher.dispatch_due", 0), ("sync.pull_all", 0),
            ("sync.ensure_directory", None), ("services.settle_pending_requests", 0), ("services.cleanup_alerts", 0),
            ("memory.enabled", False),
            ("close_old_connections", None))]  # inside the test's transaction the real one closes the connection for the next test
        for p in quiet:
            p.start()
            self.addCleanup(p.stop)
        out = io.StringIO()
        with mock.patch("core.whatsapp.send_due", return_value=2) as due:
            call_command("taskpanel_worker", "--once", stdout=out)
        due.assert_called_once_with()
        self.assertIn("sent 2 WhatsApp message(s)", out.getvalue())
        self.assertIn("worker stopped", out.getvalue())
        with mock.patch("core.whatsapp.send_due", side_effect=RuntimeError("boom")) as due, \
                mock.patch("core.management.commands.taskpanel_worker.log") as log:
            call_command("taskpanel_worker", "--once", stdout=io.StringIO())
        due.assert_called_once_with()
        log.exception.assert_called_once()  # noted, and the cycle finished

    def test_the_check_command_prints_the_status_without_the_token_and_sends_one_text(self):
        out = io.StringIO()
        with mock.patch("core.whatsapp._request", return_value={"status": "success", "data": {"status": "connected", "access_token": "leak"}}) as req:
            call_command("whatsapp_check", stdout=out)
        self.assertEqual(req.call_args.args, ("/get_status", {"instance_id": "inst-1", "access_token": "tok-secret-xyz"}))
        text = out.getvalue()
        self.assertIn('"connected"', text)
        self.assertNotIn("tok-secret", text)
        self.assertNotIn("leak", text)
        out = io.StringIO()
        with mock.patch("core.whatsapp._request", side_effect=[{"status": "success"}, SENT_OK]) as req:
            call_command("whatsapp_check", "--send", "98765 43210", "Test from JARVIS", stdout=out)
        self.assertEqual(req.call_args.args[1]["message"], "Test from JARVIS")
        self.assertIn("sent to +91 98765 43210 (api id WA-123", out.getvalue())
        row = WhatsAppMessage.objects.get()
        self.assertEqual((row.created_by, row.to_number, row.status), (self.md, NIKKI, "SENT"))
        out = io.StringIO()
        with override_settings(WATIPRO_ACCESS_TOKEN=""):
            call_command("whatsapp_check", stdout=out)
        self.assertIn("not both set", out.getvalue())


@override_settings(**ON, JARVIS_AI_ACT_ENABLED=True, JARVIS_AI_ACT_MODEL="claude-sonnet-5-5", JARVIS_AI_ACT_STRONG_MODEL="claude-opus-5-5")
class WhatsAppToolTests(BaseCase):
    """The brain's send_whatsapp tool through the act path: the model is a scripted double, the tool runs for real."""

    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        self.nikki.phone = "+919876543210"
        self.nikki.save(update_fields=["phone"])

    def say(self, text, model):
        with mock.patch("core.ai_brain.ai_available", return_value=True), mock.patch("core.act._client", return_value=model), \
                mock.patch("core.ai_brain.interpret", mock.Mock(side_effect=AssertionError("the fixed engine must not read this"))):
            r = self.md_client.post("/api/v1/assistant/interpret/", {"text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_the_brain_sends_a_whatsapp_to_a_team_member_at_once(self):
        def line(results):
            fact = results["t1_0"]
            self.assertTrue(fact["done"], fact)
            self.assertEqual((fact["to"], fact["number"], fact["status"]), ("Nikki", "+91 98765 43210", "sent"))
            self.assertIn("cannot be unsent", fact["note"])
            return {"say_en": "Nikki ko WhatsApp kar diya.", "say_hi": "Nikki को WhatsApp कर दिया।", "about": []}

        model = _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Kal 10 baje aa jana"})], line)
        with mock.patch("core.whatsapp._request", return_value=SENT_OK) as req:
            d = self.say("Nikki ko WhatsApp karo ki kal 10 baje aa jaye", model)
        # The line is the server's, said in the same round (3 Dec 2026): the model is not asked again to word it.
        self.assertEqual((d["spoken_reply"], d["reply_hi"], d["booked"], d["engine"]), ("Sent to Nikki on WhatsApp.", "Nikki को WhatsApp भेज दिया।", True, "act"))
        self.assertEqual(len(model.requests), 1)
        self.assertFalse(d["undo"])  # sent: nothing to take back
        row = WhatsAppMessage.objects.get()
        self.assertEqual((row.to_number, row.text, row.status, row.created_by, row.to_name), (NIKKI, "Kal 10 baje aa jana", "SENT", self.md, "Nikki"))
        self.assertEqual(req.call_args.args[1]["message"], "Kal 10 baje aa jana")  # the words as the speaker meant them, no signature
        self.assertIn("send_whatsapp", {t["name"] for t in model.requests[0]["tools"]})

    def test_an_empty_reply_from_the_service_is_handed_over_not_sent(self):
        # 10 Dec 2026: watipro answered with an empty body, JARVIS said "sent", and nothing reached the phone.
        model = _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Hi"})], lambda results: {"say_en": "x", "about": []})
        with mock.patch("core.whatsapp._request", return_value={}), self.assertLogs("jarvis.whatsapp", level="WARNING") as logs:
            d = self.say("Nikki ko WhatsApp karo ki Hi", model)
        self.assertEqual((d["spoken_reply"], d["reply_hi"]), ("Handed to WhatsApp for Nikki, not confirmed.", "Nikki को WhatsApp दे दिया, confirm नहीं हुआ।"))
        row = WhatsAppMessage.objects.get()
        self.assertEqual((row.status, row.api_message_id), ("SENT", ""))
        self.assertTrue(any("no message id" in line for line in logs.output), logs.output)

    def test_a_time_holds_the_text_and_undo_takes_it_back(self):
        day = tu.today_local() + timedelta(days=1)

        def line(results):
            fact = results["t1_0"]
            self.assertTrue(fact["done"], fact)
            self.assertEqual(fact["status"], "queued")
            self.assertIn("9 AM", fact["when"])
            return {"say_en": f"Kal 9 baje Nikki ko WhatsApp chala jayega.", "say_hi": "", "about": []}

        model = _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Report bhej do", "date": day.isoformat(), "time": "09:00"})], line)
        with mock.patch("core.whatsapp._request") as req:
            d = self.say("kal subah 9 baje Nikki ko WhatsApp karna ki report bhej de", model)
        req.assert_not_called()
        row = WhatsAppMessage.objects.get()
        self.assertEqual((row.status, tu.to_local(row.send_at).strftime("%Y-%m-%d %H:%M")), ("QUEUED", f"{day} 09:00"))
        self.assertTrue(d["booked"] and d["undo"])
        # The held text's line is the server's, with the moment in it (3 Dec 2026): one round, no "pushti" from the model.
        self.assertEqual((d["spoken_reply"], d["reply_hi"]), ("I'll WhatsApp Nikki tomorrow at 9 AM.", "Nikki को कल 9 बजे WhatsApp भेज दूँगा।"))
        self.assertEqual(len(model.requests), 1)
        d = self.say("undo", _FakeModel([("undo", {})], lambda r: {"say_en": r["t1_0"]["said"], "say_hi": "", "about": []}))
        row.refresh_from_db()
        self.assertEqual(row.status, "CANCELLED")
        self.assertIn("Undone", d["spoken_reply"])

    def test_the_servers_reading_of_the_time_words_wins_and_a_past_time_means_now(self):
        model = _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Meeting 4 baje hai", "when_words": "parso 4 baje"})])
        with mock.patch("core.whatsapp._request") as req:
            self.say("Nikki ko WhatsApp pe bhej do ki parso meeting 4 baje hai", model)
        req.assert_not_called()
        row = WhatsAppMessage.objects.get()
        local = tu.to_local(row.send_at)
        self.assertEqual((row.status, local.date(), local.strftime("%H:%M")), ("QUEUED", tu.today_local() + timedelta(days=2), "16:00"))
        row.delete()
        yesterday = (tu.today_local() - timedelta(days=1)).isoformat()
        model = _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Hello", "date": yesterday, "time": "10:00"})],
                           lambda r: {"say_en": "Bhej diya.", "say_hi": "", "about": []} if r["t1_0"]["status"] == "sent" else {"say_en": "?", "say_hi": "", "about": []})
        with mock.patch("core.whatsapp._request", return_value=SENT_OK):
            d = self.say("Nikki ko WhatsApp karo hello", model)
        self.assertEqual((d["spoken_reply"], WhatsAppMessage.objects.get().status), ("Sent to Nikki on WhatsApp.", "SENT"))

    def test_no_number_is_a_plain_fact_and_a_number_said_outright_works(self):
        def line(results):
            fact = results["t1_0"]
            self.assertIn("Priya's number is not known", fact["error"])
            return {"say_en": "Priya ka number mere paas nahi hai.", "say_hi": "", "about": []}

        with mock.patch("core.whatsapp._request") as req:
            d = self.say("Priya ko WhatsApp karo hello", _FakeModel([("send_whatsapp", {"to": "Priya", "text": "Hello"})], line))
            self.assertEqual((d["spoken_reply"], d["booked"]), ("Priya ka number mere paas nahi hai.", False))
            d = self.say("Zubin ko WhatsApp karo hello", _FakeModel([("send_whatsapp", {"to": "Zubin", "text": "Hello"})],
                                                                    lambda r: {"say_en": r["t1_0"]["error"], "say_hi": "", "about": []}))
            self.assertIn("nobody called Zubin", d["spoken_reply"])
        req.assert_not_called()
        self.assertFalse(WhatsAppMessage.objects.exists())
        model = _FakeModel([("send_whatsapp", {"to": "98765 43211", "text": "Hello"})],
                           lambda r: {"say_en": f"{r['t1_0']['to']} pe bhej diya.", "say_hi": "", "about": []})
        with mock.patch("core.whatsapp._request", return_value=SENT_OK):
            d = self.say("98765 43211 pe WhatsApp bhejo hello", model)
        self.assertEqual((d["spoken_reply"], WhatsAppMessage.objects.get().to_number), ("Sent to +91 98765 43211 on WhatsApp.", "919876543211"))

    def test_the_apis_refusal_reaches_the_brain_as_the_fact_it_is(self):
        def line(results):
            fact = results["t1_0"]
            self.assertEqual((fact["done"], fact["status"], fact["error"]), (False, "failed", "Instance not connected"))
            return {"say_en": "WhatsApp nahi gaya: instance connected nahi hai.", "say_hi": "", "about": []}

        with mock.patch("core.whatsapp._request", side_effect=whatsapp.WhatsAppError(400, "Instance not connected")):
            d = self.say("Nikki ko WhatsApp karo hello", _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Hello"})], line))
        self.assertEqual((d["booked"], WhatsAppMessage.objects.get().status), (False, "FAILED"))
        # A slip the API calls temporary: the row waits for the worker's retry, and the brain is told so (undo can still take it back).
        def later(results):
            fact = results["t1_0"]
            self.assertEqual((fact["done"], fact["status"]), (False, "queued"))
            self.assertIn("tries again", fact["note"])
            return {"say_en": "WhatsApp abhi down hai, main ek minute mein phir try karunga.", "say_hi": "", "about": []}

        act._recent.clear()  # noqa: SLF001 — the same sentence a moment later would be taken as the line's repeat (core/act.py)
        with mock.patch("core.whatsapp._request", side_effect=whatsapp.WhatsAppError(503, "Engine temporarily unavailable", retryable=True)):
            d = self.say("Nikki ko WhatsApp karo hello", _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Hello"})], later))
        self.assertTrue(d["undo"])

    def test_the_tool_is_not_offered_while_whatsapp_is_off_and_does_nothing_if_called(self):
        with override_settings(WATIPRO_ACCESS_TOKEN=""):
            model = _FakeModel({"say_en": "Ji.", "say_hi": "", "about": []})
            self.say("kuch nahi", model)
            names = {t["name"] for t in model.requests[0]["tools"]}
            self.assertNotIn("send_whatsapp", names)
            self.assertTrue({"send_message", "give_work", "diary"} <= names)
            with mock.patch("core.whatsapp._request") as req:
                d = self.say("Nikki ko WhatsApp karo hello", _FakeModel([("send_whatsapp", {"to": "Nikki", "text": "Hello"})],
                                                                        lambda r: {"say_en": r["t1_0"]["error"], "say_hi": "", "about": []}))
            req.assert_not_called()
            self.assertIn("not set up", d["spoken_reply"])
            self.assertFalse(WhatsAppMessage.objects.exists())
        model = _FakeModel({"say_en": "Ji.", "say_hi": "", "about": []})
        self.say("kuch nahi", model)
        self.assertIn("send_whatsapp", {t["name"] for t in model.requests[0]["tools"]})
