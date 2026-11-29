"""Is the WhatsApp line (watipro.in, core/whatsapp.py) working? Prints the instance's connection status as the API
reports it; with --send, sends ONE text and shows what the API said.

    python manage.py whatsapp_check
    python manage.py whatsapp_check --send 9876543210 "Test from JARVIS"

The token comes from backend/.env and is never printed (anything called a token in the API's reply is blanked too).
"""
import json

from django.conf import settings
from django.core.management.base import BaseCommand

from core import services, whatsapp


def _scrub(data):
    """The API's reply without anything called a token or a secret, whatever shape it comes in."""
    if isinstance(data, dict):
        return {k: ("***" if any(w in str(k).lower() for w in ("token", "secret", "password")) else _scrub(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [_scrub(v) for v in data]
    return data


class Command(BaseCommand):
    help = "Check the WhatsApp (watipro.in) connection; with --send, send one test message."

    def add_arguments(self, parser):
        parser.add_argument("--send", nargs=2, metavar=("NUMBER", "TEXT"),
                            help="Send ONE text to this number (10 digits, or 91 + 10 digits), as the MD.")

    def ok(self, text):
        self.stdout.write(self.style.SUCCESS("  ✔ " + text))

    def bad(self, text):
        self.stdout.write(self.style.ERROR("  ✘ " + text))

    def handle(self, *args, **opts):
        if not whatsapp.configured():
            self.bad("WATIPRO_INSTANCE_ID and WATIPRO_ACCESS_TOKEN are not both set in backend/.env")
            return
        self.stdout.write(f"Base URL {settings.WATIPRO_BASE_URL} · instance {settings.WATIPRO_INSTANCE_ID} · "
                          f"{'on' if whatsapp.enabled() else 'OFF (JARVIS_WHATSAPP_ENABLED=false)'}")
        try:
            data = whatsapp.status()
        except whatsapp.WhatsAppError as err:
            self.bad(f"status: HTTP {err.status} {err.message}")
            return
        self.ok("status: " + json.dumps(_scrub(data), ensure_ascii=False)[:600])
        if opts["send"]:
            self.send(*opts["send"])

    def send(self, number: str, text: str):
        digits = whatsapp.normalise_number(number)
        if not digits:
            self.bad(f"{number!r} is not an Indian number (10 digits, or 91 + 10 digits)")
            return
        md = services.get_md()
        if md is None:
            self.bad("No MD account in this database (the test message is sent as the MD).")
            return
        row = whatsapp.send_now(digits, text, user=md, about="whatsapp_check")
        if row.status == row.Status.SENT:
            self.ok(f"sent to {whatsapp.shown(digits)} (api id {row.api_message_id or '-'}, row {row.id})")
        elif row.status == row.Status.QUEUED:
            self.bad(f"not sent yet: {row.error}. The worker tries again in a minute (row {row.id}).")
        else:
            self.bad(f"{row.status.lower()}: {row.error} (row {row.id})")
