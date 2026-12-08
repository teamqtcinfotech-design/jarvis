"""manage.py warm_brain (8 Dec 2026): read the brain's prompt into the local model's cache ahead of the first sentence.

The local model on the VPS reads about 43 tokens a second, and the brain's prefix (the compact prompt, the MD's
memory block, the tools) is some 5,000 tokens: read cold, the day's first sentence takes about three minutes and the
phone gives up. This reads it once, with one throwaway word of answer, so the first real sentence reads only its own
words. Run it after a deploy or a restart of the model (deploy/deploy.sh does, in the background), and the worker runs
it after the night's reading, when the memory block changes.
"""
from django.core.management.base import BaseCommand, CommandError

from core import act, brains


class Command(BaseCommand):
    help = "Read the brain's prompt into the local model's cache ahead of the day's first sentence."

    def handle(self, *args, **opts):
        if not brains.local():
            self.stdout.write("The brain is not the local model (JARVIS_AI_PROVIDER is not ollama): nothing to warm.")
            return
        self.stdout.write("Reading the brain's prompt into the local model (this takes a few minutes when the cache is cold)…")
        try:
            stats = act.warm_local_brain()
        except Exception as err:  # noqa: BLE001 — the reason is the whole point of the message
            raise CommandError(f"The local model could not be warmed: {type(err).__name__}: {str(err)[:200]}") from err
        if stats is None:
            raise CommandError("No MD account: nothing to warm.")
        self.stdout.write(self.style.SUCCESS(
            f"Warm: {stats['prompt_tokens']} tokens of prompt ({stats['cached_tokens']} already cached) read in "
            f"{stats['read_ms'] / 1000:.1f} s, {stats['total_ms'] / 1000:.1f} s in all. The next sentence reads only its own words."))
