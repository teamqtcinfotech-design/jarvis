"""How well the local model reads his sentences, and how fast (10 Dec 2026): his own words from his phone, each sent
to the reader's ONE call (core/reader.py) and checked against what it should read. Reading only: nothing is written,
no lane runs, no diary is touched — it is safe on the live server.

    python manage.py reader_bench            # every sentence, a line each, then the score and the times
    python manage.py reader_bench --only 5   # the first five

Each line: right or wrong, the time, the sentence, what the model read, and what code would then do with it (act,
or hand it to the full brain and why)."""
from time import monotonic

from django.core.management.base import BaseCommand

from core import ollama, reader

# (what he said, the intent(s) that are right, words a slot must hold)
BENCH = [
    ("Hi", {"chat"}, {}),
    ("kaise ho tum", {"chat"}, {}),
    ("Tumhara naam kya h?", {"chat"}, {}),
    ("thank you yaar", {"chat"}, {}),
    ("Kal 10 bje aakash k satg meeting rkhdo", {"meeting"}, {"who": "aakash", "when": "10"}),
    ("Aakash k saath meeting schedule kro kal 10 bje", {"meeting"}, {"who": "aakash", "when": "10"}),
    ("parso 3 bje Gupta ji ke saath call rakh do", {"meeting"}, {"who": "gupta", "when": "3"}),
    ("Mehta ji se kal 11 bje milna hai fix kr do", {"meeting"}, {"who": "mehta", "when": "11"}),
    ("9876543210 pe whatsapp kr do ki kal aa jana", {"whatsapp"}, {"who": "9876543210"}),
    ("Aakash ko whatsapp pe bolo hello", {"whatsapp"}, {"who": "aakash"}),
    ("Nikki ko bolo kal tak report bhej de", {"work"}, {"who": "nikki"}),
    ("mansi ko kl 11 bje office aane ka kaam do", {"work"}, {"who": "mansi"}),
    ("mujhe kal 5 baje Sharma ji ko call karne ka yaad dilana", {"remind"}, {"when": "5"}),
    ("Ankur sir ka number btao", {"number"}, {"who": "ankur"}),
    ("aakash ka no. kya h", {"number"}, {"who": "aakash"}),
    ("Mansi ke saare kaam dikhao", {"person_work"}, {"who": "mansi"}),
    ("Nikki ka kitna kaam pending hai", {"person_work"}, {"who": "nikki"}),
    ("main bhi theek hun Meri cal Kitni meeting hai aur kis time hai sab Mujhe Batao detail mein", {"list", "count"}, {"day": "kal"}),
    ("kal meri kaun kaun si meetings hai", {"list"}, {"day": "kal"}),
    ("parso kitne kaam hain", {"count"}, {"day": "parso"}),
    ("Sharma ji wali meeting kitne bje ki h", {"item_question"}, {"target": "sharma"}),
    ("verma ji wali meeting kiske saath hai", {"item_question"}, {"target": "verma"}),
    ("usko parso 11 baje kar do", {"move"}, {"target": "isko", "when": "11"}),
    ("Demat wala kaam kal 9 bje pe daal do", {"move"}, {"target": "demat", "when": "9"}),
    ("Demat wala kaam ho gaya", {"done"}, {"target": "demat"}),
    ("verma ji wali meeting cancel kar do", {"cancel"}, {"target": "verma"}),
    ("verma ji wali meeting cancel mat karna", {"other", "cancel"}, {}),
    ("agli meeting kab hai", {"next"}, {}),
    ("abhi free hoon kya", {"free"}, {}),
    ("kal mera free time kab hai", {"free"}, {"day": "kal"}),
    ("kya kya pending hai", {"pending"}, {}),
    ("meri team dikhao", {"team"}, {}),
    ("aaj ka plan dikhao", {"plan"}, {}),
    ("Aakash ka number batao aur Nikki ke pending kaam bhi", {"number"}, {"who": "aakash"}),
    ("aaj kya kya hai aur kal kitni meetings hain", {"list"}, {"day": "aaj"}),
    ("Mansi ka kaam dekh ke batao sabse zaroori kya hai aur kyun", {"other"}, {}),
    ("Message nhi gaya check kro kyu", {"other"}, {}),
    ("To mansi aur akash k sath ek sath meeting kaise ho skti h", {"other"}, {}),
]


class Command(BaseCommand):
    help = "Send his sentences to the reader's model (reading only, nothing written) and score them, with the times."

    def add_arguments(self, parser):
        parser.add_argument("--only", type=int, default=0, help="Only the first N sentences.")

    def handle(self, *args, **opts):
        cases = BENCH[: opts["only"]] if opts["only"] else BENCH
        from core import brains  # noqa: PLC0415
        from django.conf import settings  # noqa: PLC0415
        where = f"{ollama.model_name()} at {ollama.base_url()}" if brains.local() else f"{settings.JARVIS_READER_MODEL} ({brains.provider()})"
        self.stdout.write(f"Reader model {where}; {len(cases)} sentences, reading only.\n")
        right, times, acts = 0, [], 0
        for said, good, holds in cases:
            started = monotonic()
            reading = reader._ask(said)  # noqa: SLF001 — the reader's own call, nothing after it
            secs = monotonic() - started
            times.append(secs)
            if reading in (None, reader._UNREACHABLE):  # noqa: SLF001
                self.stdout.write(self.style.ERROR(f"  ✘ {secs:4.1f}s  {said!r}: {'model out of reach' if reading else 'no reading'}"))
                continue
            intent = str(reading.get("intent") or "")
            slots = {k: reader._clean(reading.get(k)) for k in ("who", "what", "when", "target", "day", "kind", "ask")}  # noqa: SLF001
            slots["who"] = reader._bare_name(slots["who"])  # noqa: SLF001
            slots["say"] = str(reading.get("say") or "")
            ok = intent in good and all(w in str(slots.get(k) or "").lower() for k, w in holds.items())
            right += ok
            if intent == "chat":
                fate = "says: " + slots["say"][:60] if slots["say"] and not reader._echo(slots["say"], said) else "full brain (no reply / echo)"  # noqa: SLF001
            else:
                why = reader._doubt(intent, slots, said)  # noqa: SLF001
                sentence = "" if why else reader.canonical(intent, slots)
                fate = f"code does: {sentence!r}" if sentence else f"full brain ({why or 'no lane sentence'})"
                if reading.get("also"):
                    fate += f" + also {[a.get('intent') for a in reading['also'] if isinstance(a, dict)]}"
            acts += fate.startswith(("code", "says"))
            shown = {k: v for k, v in slots.items() if v and k != "say"}
            line = f"  {'✔' if ok else '✘'} {secs:4.1f}s  {said!r}\n        read {intent} {shown}\n        → {fate}"
            self.stdout.write(self.style.SUCCESS(line) if ok else self.style.WARNING(line))
        if times:
            times_sorted = sorted(times)
            p90 = times_sorted[min(len(times_sorted) - 1, int(len(times_sorted) * 0.9))]
            self.stdout.write(f"\nRight: {right} of {len(cases)}. Done by code without the full brain: {acts} of {len(cases)}.")
            self.stdout.write(f"Time per sentence: average {sum(times) / len(times):.1f} s, 90% under {p90:.1f} s, slowest {max(times):.1f} s.")
