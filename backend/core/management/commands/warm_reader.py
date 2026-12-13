"""manage.py warm_reader (13 Dec 2026): one throwaway reading on Claude right after a deploy.

Live on 13 Dec the first sentences after the deploy took 12-26 s (Claude prepares a changed reading form on its first
use, and the hour's prompt was cold), and the reader called that "the model out of reach". deploy/deploy.sh runs this
in the background after the reload, so the first sentence he says reads in 1-2 s. Nothing happens when the brain is not
Claude (the Mac's model has warm_brain; GPT has no reader). One short call: about 4,000 tokens of prompt written.
"""
from django.core.management.base import BaseCommand, CommandError

from core import reader


class Command(BaseCommand):
    help = "Prepare the reader on Claude ahead of the first sentence (after a deploy)."

    def handle(self, *args, **opts):
        try:
            secs = reader.warm()
        except Exception as err:  # noqa: BLE001 — the reason is the whole point of the message
            raise CommandError(f"The reader could not be warmed: {type(err).__name__}: {str(err)[:200]}") from err
        if secs is None:
            self.stdout.write("The reader is not on Claude here: nothing to warm.")
            return
        self.stdout.write(self.style.SUCCESS(f"Reader warm on Claude in {secs:.1f} s."))
