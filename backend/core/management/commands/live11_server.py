"""The GPT-Live relay (30 Nov 2026): phones keep one WebSocket here; the relay holds the OpenAI GPT-Live-1.1 session.

    python manage.py live11_server --port 8012

See core/live11.py. The laptop reaches it over `adb reverse tcp:8012 tcp:8012`; live, PM2 runs it beside the walkie."""
import asyncio

from django.conf import settings
from django.core.management.base import BaseCommand

from core import live11


class Command(BaseCommand):
    help = "Run the GPT-Live relay (full-duplex voice line through JARVIS's own server)."

    def add_arguments(self, parser):
        parser.add_argument("--port", type=int, default=settings.JARVIS_LIVE11_PORT)

    def handle(self, *args, **opts):
        try:
            asyncio.run(live11.serve(opts["port"]))
        except KeyboardInterrupt:
            pass
