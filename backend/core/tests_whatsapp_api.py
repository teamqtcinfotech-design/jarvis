"""The message sheet's door (29 Nov 2026): a WhatsApp text to a person JARVIS knows (or a number), now or held for a
moment, the last ones to them, a held one stopped; contacts with their numbers."""
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from core import services, whatsapp
from core.models import Contact, WhatsAppMessage
from core.tests import BaseCase
from core.tests_whatsapp import NIKKI, ON, SENT_OK, _Reply


@override_settings(**ON)
class WhatsAppApiTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        self.nikki.phone = "+91 98765 43210"
        self.nikki.save(update_fields=["phone"])

    def test_a_text_to_a_known_person_goes_now_and_shows_in_the_history(self):
        with mock.patch("core.whatsapp._request", return_value=_Reply(200, SENT_OK)) as req:
            r = self.md_client.post("/api/v1/whatsapp/messages/", {"to": "Nikki", "text": "Kal 10 baje aa jaiye"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["status"], r.json()["to"], r.json()["number"]), ("sent", "Nikki", "+91 98765 43210"))
        self.assertEqual(req.call_count, 1)
        r = self.md_client.get("/api/v1/whatsapp/messages/?to=Nikki")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([m["text"] for m in r.json()["results"]], ["Kal 10 baje aa jaiye"])
        # Another person's history is not this one's.
        self.assertEqual(self.md_client.get("/api/v1/whatsapp/messages/?to=Priya").json()["results"], [])

    def test_a_held_text_waits_for_its_moment_and_can_be_stopped(self):
        at = (timezone.now() + timedelta(hours=2)).replace(microsecond=0)
        with mock.patch("core.whatsapp._request") as req:
            r = self.md_client.post("/api/v1/whatsapp/messages/", {"to": "98765 43210", "text": "Reminder: papers", "send_at": at.isoformat()}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["status"], "queued")
        req.assert_not_called()
        row = WhatsAppMessage.objects.get(id=r.json()["id"])
        self.assertEqual(row.send_at, at)
        r = self.md_client.delete(f"/api/v1/whatsapp/messages/{row.id}/")
        self.assertEqual(r.status_code, 204)
        self.assertEqual(WhatsAppMessage.objects.get(id=row.id).status, WhatsAppMessage.Status.CANCELLED)
        # Gone already: not stoppable twice.
        self.assertEqual(self.md_client.delete(f"/api/v1/whatsapp/messages/{row.id}/").status_code, 409)

    def test_a_person_without_a_number_is_said_so_and_nothing_goes(self):
        with mock.patch("core.whatsapp._request") as req:
            r = self.md_client.post("/api/v1/whatsapp/messages/", {"to": "Priya", "text": "Hi"}, format="json")
        self.assertEqual(r.status_code, 422, r.content)
        self.assertEqual(r.json()["code"], "no_number")
        req.assert_not_called()
        with override_settings(JARVIS_WHATSAPP_ENABLED=False):
            r = self.md_client.post("/api/v1/whatsapp/messages/", {"to": "Nikki", "text": "Hi"}, format="json")
        self.assertEqual(r.status_code, 503)

    def test_a_contact_carries_the_number_a_text_to_that_name_uses(self):
        r = self.md_client.post("/api/v1/contacts/", {"name": "Sharma ji", "phone": "98765 00000", "note": "Sharma Traders"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["phone"], r.json()["phone_shown"]), ("919876500000", "+91 98765 00000"))
        self.assertEqual(whatsapp.number_for(self.md, "Sharma ji"), ("919876500000", "Sharma ji (contact)"))
        # The same name again only updates; a wrong number is refused; the number can be changed.
        self.assertEqual(self.md_client.post("/api/v1/contacts/", {"name": "sharma ji", "note": "the CA"}, format="json").json()["note"], "the CA")
        self.assertEqual(Contact.objects.filter(owner=self.md).count(), 1)
        self.assertEqual(self.md_client.post("/api/v1/contacts/", {"name": "Verma", "phone": "12345"}, format="json").status_code, 422)
        cid = r.json()["id"]
        r = self.md_client.patch(f"/api/v1/contacts/{cid}/", {"phone": "+91 90000 11111"}, format="json")
        self.assertEqual((r.status_code, r.json()["phone"]), (200, "919000011111"))
        self.assertEqual(json.loads(self.md_client.get("/api/v1/contacts/").content)["results"][0]["phone_shown"], "+91 90000 11111")
        # The PA's contacts are her own: the MD's does not show to her, and she cannot change it.
        self.assertEqual(self.pa_client.get("/api/v1/contacts/").json()["results"], [])
        self.assertEqual(self.pa_client.patch(f"/api/v1/contacts/{cid}/", {"phone": "+91 90000 22222"}, format="json").status_code, 404)
        self.assertEqual(whatsapp.number_for(self.md, "Nikki"), (NIKKI, "Nikki"))  # the team's own numbers as before
