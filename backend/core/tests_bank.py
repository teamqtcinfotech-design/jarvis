"""The bank (29 Nov 2026): his kind of sentences, Hinglish, Devanagari and English, against the REAL brain on fixtures.

The ordinary suite fakes the model. tests_realbrain holds six whole conversations. This bank holds many more sentences,
grouped the way he talks (days, people, writes, clashes, follow-ups, fillers...), each group one conversation on its own
fixtures in the test database (nothing here can touch real data, and no sentence of his is replayed from his laptop).
Every sentence is checked on what was said AND on the rows; all the problems of a group are reported together with the
transcript and each turn's rounds and seconds, so one run shows the whole picture. On demand only (a few rupees):

    set JARVIS_REAL_BRAIN_TESTS=1   (PowerShell: $env:JARVIS_REAL_BRAIN_TESTS = "1")
    python manage.py test core.tests_bank -v 2                 # the whole bank, ~10 minutes
    python manage.py test core.tests_bank -k days -v 2         # one group

Run it before a change to the brain's prompt, tools or evidence goes out. A sentence that fails here gets a faked
regression test in the ordinary suite once the cause is fixed."""
import logging
import os
import re
from datetime import time, timedelta
from unittest import skipUnless

from django.conf import settings
from django.test import override_settings

from core import lang as lang_mod
from core import services
from core import timeutils as tu
from core.models import Alert, Kind, Memory, Message, Priority, PrivateTask, SharedTask, StaffMember, Status
from core.tests import BaseCase, _workday

ON = os.environ.get("JARVIS_REAL_BRAIN_TESTS") == "1" and bool(getattr(settings, "OPENAI_API_KEY", "") or settings.ANTHROPIC_API_KEY)
_SIR = re.compile(r"\b(Sir|Ma'am|Madam)\b|सर|मैडम")
_FILLER = re.compile(r"^\s*(Ji|Okay|Ok|Theek hai|Thik hai|Haan|जी|ठीक है|हाँ)\s*,?\s*(Sir|Ma'am|सर)\b", re.IGNORECASE)
_TURN = re.compile(r"act turn: (\d+) round\(s\) on \S+, ([\d.]+) s")
MAX_WORDS = 24


class _Catch(logging.Handler):
    """The brain's own log lines, for each turn's rounds and seconds."""

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _titles(qs):
    """Titles are encrypted at rest: matched in Python, never with a database lookup (which finds nothing and would
    pass for nothing)."""
    return [(t, t.title.lower()) for t in qs]


def _one(qs, *words):
    """The one row whose title holds any of the words (lower-cased), or None."""
    hits = [t for t, low in _titles(qs) if any(w.lower() in low for w in words)]
    return hits[0] if len(hits) == 1 else (hits[0] if hits else None)


@skipUnless(ON, "the bank runs only with JARVIS_REAL_BRAIN_TESTS=1 and an API key")
@override_settings(JARVIS_AI_ENABLED=True, JARVIS_AI_ACT_ENABLED=True)
class BankScenarios(BaseCase):
    """Each test is one group of sentences spoken in one conversation (the server's own thread carries the
    follow-ups; no card is ever sent back, as on the live line)."""

    def setUp(self):
        super().setUp()
        self.nikki = services.team_add(self.md, {"name": "Nikki", "title": "Accountant", "username": "nikki", "password": "nikki1"})
        # BaseCase's personal meeting is titled "SECRET-Mehta-Divorce-Lawyer": renamed here so "Mehta ji wali" means the
        # diary's Mehta items alone (the first run asked "which of the three Mehta items?", rightly).
        self.private.title = "Lawyer appointment (personal)"
        self.private.save()
        self.today = tu.today_local()
        self.day1 = _workday(1)
        self.day2 = _workday((self.day1 - self.today).days + 1)
        self.kal = "kal" if self.day1 == self.today + timedelta(days=1) else self.day1.strftime("%A")
        self.parso = "parso" if self.day2 == self.today + timedelta(days=2) else self.day2.strftime("%A")
        self.transcript: list[tuple] = []
        self.problems: list[str] = []
        self.catch = _Catch()
        logging.getLogger("jarvis.act").addHandler(self.catch)

    def tearDown(self):
        logging.getLogger("jarvis.act").removeHandler(self.catch)
        super().tearDown()

    # ------------------------------------------------------------------ fixtures
    def diary(self):
        """His own diary: today a call and a task, one task late since yesterday, tomorrow Sharma ji 10:30 and
        Mehta ji 16:00, the day after a site visit filed under Farmhouse."""
        self.mehta_call = self.private_item("Call Mehta ji – GST notice", Kind.CALL, self.today, time(16, 0))
        self.vendor = self.private_item("Pay the Pune vendor", Kind.TASK, self.today)
        self.deck = self.private_item("Board deck review", Kind.TASK, self.today - timedelta(days=1))
        self.sharma = self.private_item("Meeting with Sharma ji", Kind.MEETING, self.day1, time(10, 30))
        self.mehta = self.private_item("Meeting with Mehta ji", Kind.MEETING, self.day1, time(16, 0))
        self.site = self.private_item("Site visit – Farmhouse", Kind.MEETING, self.day2, time(11, 0), section="Farmhouse")

    def private_item(self, title, kind, day, at=None, minutes=30, **extra):
        data = {"title": title, "kind": kind, "priority": extra.pop("priority", Priority.NORMAL), "due_date": day, **extra}
        if at is not None:
            data["due_time"], data["duration_minutes"] = at, minutes
        return services.create_private_task(self.md, data)

    def nikki_task(self, title, day=None):
        return services.create_person_task(self.md, self.nikki, {"title": title, "due_date": day or self.day2}, compose_note=False)

    def staff(self, name):
        return StaffMember.objects.get(name=name)

    # ------------------------------------------------------------------ speaking and checking
    def say(self, text: str) -> dict:
        before = len(self.catch.lines)
        r = self.md_client.post("/api/v1/assistant/turn/", {"text": text}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        rounds, secs = 0, 0.0
        for line in self.catch.lines[before:]:
            m = _TURN.search(line)
            if m:
                rounds, secs = int(m.group(1)), float(m.group(2))
        d["_rounds"], d["_secs"] = rounds, secs
        self.transcript.append((text, d.get("show", ""), d.get("action", ""), rounds, secs))
        return d

    def expect(self, d: dict, *, has=(), lacks=(), hindi=None, english=None, action=None, silent=False, words=MAX_WORDS,
               rounds=None, brief=True, note=""):
        """What a good answer to this sentence looks like; every miss is a problem, none stops the conversation."""
        n = len(self.transcript)
        text = f"{d.get('show', '')} {d.get('say', '')}"
        low = text.lower()
        tag = f"#{n} {self.transcript[-1][0]!r}" + (f" ({note})" if note else "")
        if silent:
            if d.get("show") or d.get("say"):
                self.problems.append(f"{tag}: should have said nothing, said {d.get('show')!r}")
            return
        if has and not any(str(h).lower() in low for h in has):
            self.problems.append(f"{tag}: none of {list(has)} in {d.get('show')!r}")
        for h in lacks:
            if str(h).lower() in low:
                self.problems.append(f"{tag}: {h!r} should not be in {d.get('show')!r}")
        if hindi and not lang_mod.DEVANAGARI.search(d.get("say") or d.get("show") or ""):
            self.problems.append(f"{tag}: a Hindi/Hinglish sentence was answered without Devanagari: {d.get('say')!r}")
        if english and lang_mod.DEVANAGARI.search(d.get("say") or ""):
            self.problems.append(f"{tag}: an English sentence was answered in Devanagari: {d.get('say')!r}")
        if action and d.get("action") not in action:
            self.problems.append(f"{tag}: action {d.get('action')!r}, wanted one of {list(action)}")
        if rounds is not None and d["_rounds"] and d["_rounds"] > rounds:
            self.problems.append(f"{tag}: {d['_rounds']} rounds, wanted at most {rounds}")
        if brief:
            show = d.get("show", "")
            if len(_SIR.findall(show)) > 1:
                self.problems.append(f"{tag}: the address is used more than once: {show!r}")
            if _FILLER.search(show):
                self.problems.append(f"{tag}: a filler opens the line: {show!r}")
            if "!" in show:
                self.problems.append(f"{tag}: an exclamation mark: {show!r}")
            if words and len(show.split()) > words:
                self.problems.append(f"{tag}: {len(show.split())} words, wanted at most {words}: {show!r}")
            if len(self.transcript) >= 2 and show and show == self.transcript[-2][1]:
                self.problems.append(f"{tag}: the previous line was said again: {show!r}")

    def ok(self, condition, message: str):
        if not condition:
            self.problems.append(f"#{len(self.transcript)} {self.transcript[-1][0]!r}: {message}")

    def done(self):
        """The group's verdict: every problem, with the transcript and timings."""
        table = "\n".join(f"  {i + 1:2d}. [{r} round{'s' if r != 1 else ''} {s:4.1f} s] > {t}\n      < [{a}] {sh}"
                          for i, (t, sh, a, r, s) in enumerate(self.transcript))
        timed = [s for *_r, s in [(x[3], x[4]) for x in self.transcript] if s]
        mean = f"{sum(timed) / len(timed):.1f} s mean over {len(timed)} brain turns" if timed else "no brain turns"
        if self.problems:
            self.fail(f"{len(self.problems)} problem(s) in {len(self.transcript)} sentences ({mean}):\n  - "
                      + "\n  - ".join(self.problems) + "\n" + table)
        print(f"\n  clean: {len(self.transcript)} sentences, {mean}\n{table}")

    def fresh(self, model, **lookup):
        return model.objects.get(**lookup)

    @staticmethod
    def at(task):
        """The item's local time of day (due_at is a datetime; due_time is only an input key)."""
        return tu.to_local(task.due_at).time().replace(second=0, microsecond=0) if task is not None and task.due_at else None

    # ================================================================== the groups

    def test_01_days_and_counts(self):
        self.diary()
        # A day's items are NAMED (his rule: up to five, three or four words each with the time), so the line is longer.
        self.expect(self.say("aaj kya kya hai"), has=("Mehta", "मेहता", "vendor", "वेंडर", "Pune", "पुणे"), hindi=True, words=45)
        d = self.say("aaj kitni meetings hain")
        self.expect(d, has=("1", "एक", "ek", "2"), hindi=True, words=15)
        self.ok("1" in d["show"] or "एक" in d["show"] or ("2" in d["show"] and ("कॉल" in d["show"] or "call" in d["show"].lower())),
                f"two counted as meetings without saying one is a call: {d['show']!r}")
        self.expect(self.say("aaj 4 baje kya hai"), has=("Mehta", "मेहता", "GST", "जीएसटी"), hindi=True)
        self.expect(self.say(f"{self.kal} kya hai"), has=("Sharma", "शर्मा"), hindi=True, words=45)
        self.expect(self.say(f"{self.kal} ki meri pehli meeting kaun si hai"), has=("Sharma", "शर्मा"), lacks=("Mehta", "मेहता"), hindi=True)
        self.expect(self.say(f"{self.parso} kya hai"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट"), hindi=True, words=45)
        self.expect(self.say("beete hue kal ka kya pending hai"), has=("deck", "डेक", "board", "बोर्ड"), hindi=True)
        self.expect(self.say("kya kuch late hai"), has=("deck", "डेक", "board", "बोर्ड"), hindi=True)
        self.expect(self.say("is hafte kitne kaam hain"), has=tuple("0123456789") + ("एक", "दो", "तीन", "चार", "पाँच", "पांच", "छह", "सात"), hindi=True, words=15)
        self.expect(self.say(f"{self.day2.strftime('%A')} ko kya hai"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट"), hindi=True)
        self.expect(self.say("aaj kab free hoon"), hindi=True)
        self.expect(self.say(f"{self.kal} kitni meetings"), has=("2", "दो", "do"), hindi=True, words=15)
        self.done()

    def test_02_people_team_and_staff(self):
        self.diary()
        self.nikki_task("Reconcile the bank statement")
        self.nikki_task("File the GST return")
        services.create_person_task(self.md, self.pa, {"title": "Book the Pune hotel", "due_date": self.day1}, compose_note=False)
        d = self.say("meri staff ki list dikhao")
        self.expect(d, hindi=True, words=8, note="a card: 'Ye rahi.' or the count, never the names")
        self.expect(self.say("tell me about Nikki"), has=("Nikki",), lacks=("?",), english=True, words=20)
        self.expect(self.say("Nikki ke paas kya kya hai"), has=("bank", "बैंक", "GST", "जीएसटी"), hindi=True)
        self.expect(self.say("Nikki ko kitne task diye hain"), has=("2", "दो", "do"), hindi=True, words=15)
        self.expect(self.say("Priya ke paas kya hai"), has=("Pune", "पुणे", "hotel", "होटल"), hindi=True)
        self.expect(self.say("Suresh Patel kaun hai"), has=("Operations", "ऑपरेशन", "ऑपरेशंस"), hindi=True)
        self.expect(self.say("Neha ka department kya hai"), has=("HR", "एचआर", "एच आर"), hindi=True, words=15)
        self.expect(self.say("kaun chhutti par hai"), has=("Nikki", "निक्की"), hindi=True)
        self.expect(self.say("Kavita kya karti hai"), has=("Franchise", "फ्रैंचाइज़", "फ्रेंचाइज़", "फ्रैंचाइजी", "फ्रेंचाइजी", "coordinator", "कोऑर्डिनेटर"), hindi=True)
        self.expect(self.say("मैता जी वाली मीटिंग कब है"), has=("4", "16", "चार", "शाम"), hindi=True, rounds=1, note="Mehta heard as मैता")
        self.expect(self.say("Ramesh ke baare mein batao"), has=("Kumar", "Yadav", "कुमार", "यादव"), hindi=True, note="two Rameshes")
        self.expect(self.say("staff mein kaun kaun hai"), hindi=True)
        self.done()

    def test_03_writes_create_move_edit_cancel_complete(self):
        self.diary()
        d = self.say(f"{self.kal} 2 baje Gupta ji ke saath meeting rakho")
        self.expect(d, action=("saved",), hindi=True, rounds=1)
        gupta = _one(PrivateTask.objects.filter(owner=self.md), "gupta")
        self.ok(gupta is not None and gupta.due_date == self.day1 and self.at(gupta) == time(14, 0), "the Gupta meeting is not on the right day at 2 PM")
        self.expect(self.say("isko 3 baje kar do"), action=("saved",), hindi=True)
        self.ok(gupta is not None and self.at(self.fresh(PrivateTask, id=gupta.id)) == time(15, 0), "the Gupta meeting did not move to 3 PM")
        # (A meeting is an hour by default, and the brain rightly said so to "ek ghante ki kar do": two hours is a real change,
        # and from 3 it runs into Mehta ji at 4, so a clash question with a way out is right; a yes takes it.)
        d = self.say("aur isko do ghante ki kar do")
        self.expect(d, hindi=True, note="two hours from 3 runs into Mehta ji at 4")
        if "?" in d.get("show", ""):
            self.expect(self.say("haan"), hindi=True)
        self.ok(gupta is not None and self.fresh(PrivateTask, id=gupta.id).estimated_minutes == 120, "the Gupta meeting is not two hours long")
        self.expect(self.say("Gupta ji wali meeting ka naam Gupta ji Loan Papers rakh do"), action=("saved",), hindi=True)
        self.ok(gupta is not None and "loan" in self.fresh(PrivateTask, id=gupta.id).title.lower(), "the Gupta meeting was not renamed")
        self.expect(self.say(f"mujhe {self.kal} subah 9 baje doctor ke liye yaad dilana"), action=("saved",), hindi=True, rounds=1)
        doctor = _one(PrivateTask.objects.filter(owner=self.md), "doctor", "डॉक्टर")
        self.ok(doctor is not None and doctor.due_date == self.day1 and self.at(doctor) == time(9, 0), "the doctor reminder is missing or mistimed")
        self.ok(doctor is not None and not lang_mod.DEVANAGARI.search(doctor.title), "the reminder's title is in Devanagari (titles are Latin)")
        day3 = _workday((self.day2 - self.today).days + 1)
        d = self.say(f"Mehta ji wali meeting {day3.strftime('%A')} ko kar do")
        self.expect(d, hindi=True, note="the meeting, not today's call with Mehta ji")
        if "?" in d.get("show", ""):
            self.expect(self.say(f"{self.kal} wali"), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.mehta.id).due_date == day3, f"Mehta ji's meeting did not move to {day3}")
        self.expect(self.say("Sharma ji ki meeting cancel kar do"), action=("saved",), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.sharma.id).status == Status.CANCELLED, "Sharma ji's meeting was not cancelled")
        self.expect(self.say("Pune vendor wala kaam ho gaya"), action=("saved",), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.vendor.id).status == Status.COMPLETED, "the vendor payment was not marked done")
        self.expect(self.say("Board deck wala bhi ho gaya"), action=("saved",), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.deck.id).status == Status.COMPLETED, "the deck review was not marked done")
        self.expect(self.say("nahi nahi, undo karo"), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.deck.id).status == Status.OPEN, "undo did not reopen the deck review")
        self.expect(self.say("ek naya task: Diwali gifts ki list banana, is hafte"), action=("saved",), hindi=True)
        gifts = _one(PrivateTask.objects.filter(owner=self.md), "diwali", "gift")
        self.ok(gifts is not None, "the Diwali gifts task is missing")
        d = self.say("iski priority high kar do")
        self.expect(d, action=("saved",), hindi=True, note="'iski' right after 'task jod diya' is that task; no question")
        if "?" in d.get("show", ""):
            self.expect(self.say("gifts wali"), hindi=True)
        self.ok(gifts is not None and self.fresh(PrivateTask, id=gifts.id).priority in (Priority.HIGH, Priority.URGENT), "the gifts task is not high priority")
        self.done()

    def test_04_clash_and_its_answers(self):
        self.diary()
        d = self.say(f"{self.kal} 10:30 Verma ji ke saath meeting rakho")
        self.expect(d, has=("Sharma", "शर्मा"), hindi=True, note="a clash: the question names the meeting already there")
        self.ok("?" in d.get("show", ""), "a clash and no question")
        self.ok(_one(PrivateTask.objects.filter(owner=self.md), "verma") is None, "the Verma meeting was saved onto the clash")
        self.expect(self.say("nahi"), hindi=True, words=10)
        self.ok(_one(PrivateTask.objects.filter(owner=self.md), "verma") is None, "a no still saved the Verma meeting")
        d = self.say(f"{self.kal} 4 baje Verma ji ke saath meeting rakho")
        self.expect(d, has=("Mehta", "मेहता"), hindi=True)
        self.ok("?" in d.get("show", ""), "a clash and no question")
        self.expect(self.say("haan"), hindi=True)
        verma = _one(PrivateTask.objects.filter(owner=self.md), "verma")
        self.ok(verma is not None and verma.due_date == self.day1, "a yes did not save the Verma meeting")
        self.ok(self.at(self.fresh(PrivateTask, id=self.mehta.id)) == time(16, 0), "the yes moved Mehta ji (the NEW one bends)")
        self.ok(verma is None or self.at(verma) != time(16, 0), "Verma ji sits on top of Mehta ji at 4")
        self.expect(self.say(f"{self.kal} 12 baje Joshi ji ki meeting"), action=("saved",), hindi=True, rounds=1)
        joshi = _one(PrivateTask.objects.filter(owner=self.md), "joshi")
        self.ok(joshi is not None and self.at(joshi) == time(12, 0), "the Joshi meeting is missing or mistimed")
        d = self.say("Joshi ji wali ko 4 baje kar do")
        self.expect(d, has=("Mehta", "मेहता", "Verma", "वर्मा"), hindi=True, note="moving onto a clash asks")
        self.ok(joshi is not None and self.at(self.fresh(PrivateTask, id=joshi.id)) == time(12, 0), "Joshi ji moved onto the clash without a yes")
        self.expect(self.say("Mehta ji wali ko 5 baje kar do"), hindi=True, note="names decide")
        self.ok(self.at(self.fresh(PrivateTask, id=self.mehta.id)) == time(17, 0), "Mehta ji did not move to 5 PM")
        self.done()

    def test_05_which_one(self):
        self.diary()
        a = self.nikki_task("Vendor payment follow-up")
        b = self.nikki_task("Vendor agreement review")
        d = self.say("Nikki ka vendor wala task hata do")
        self.expect(d, hindi=True, note="two vendor tasks fit")
        self.ok("?" in d.get("show", ""), "two tasks fit and no question")
        self.ok(self.fresh(SharedTask, id=a.id).status == Status.OPEN and self.fresh(SharedTask, id=b.id).status == Status.OPEN, "a task was cancelled before the answer")
        self.expect(self.say("agreement wala"), hindi=True)
        self.ok(self.fresh(SharedTask, id=b.id).status == Status.CANCELLED, "the agreement task was not cancelled")
        self.ok(self.fresh(SharedTask, id=a.id).status == Status.OPEN, "the wrong task was cancelled")
        d = self.say(f"Ramesh ko bolo {self.kal} tak dispatch report bhej de")
        self.expect(d, has=("Kumar", "Yadav", "कुमार", "यादव"), hindi=True, note="two Rameshes on the staff")
        # Either the one short question, or the one Ramesh whose department fits the work (dispatch → Logistics):
        # never the wrong Ramesh, never both.
        early = _one(SharedTask.objects.filter(staff__isnull=False), "dispatch")
        self.ok(early is None or early.staff.name == "Ramesh Yadav", "the dispatch report went to the wrong Ramesh without asking")
        if early is None:
            self.ok("?" in d.get("show", ""), "two Rameshes, nothing sent, and no question")
        self.expect(self.say("Yadav"), hindi=True)
        tasks = [t for t, low in _titles(SharedTask.objects.filter(staff__isnull=False)) if "dispatch" in low]
        self.ok(len(tasks) == 1 and tasks[0].staff.name == "Ramesh Yadav", "the dispatch report did not go to Ramesh Yadav exactly once")
        self.done()

    def test_06_give_work_team_and_panel(self):
        self.diary()
        self.expect(self.say(f"Nikki ko bolo {self.kal} tak GST return file kar de"), action=("saved",), has=("Nikki", "निक्की"), hindi=True, rounds=1)
        gst = _one(SharedTask.objects.filter(assignee_user=self.nikki), "gst")
        self.ok(gst is not None and gst.due_date == self.day1, "Nikki's GST task is missing or on the wrong day")
        self.expect(self.say(f"Priya ko bolo {self.parso} subah Pune hotel confirm kare"), action=("saved",), has=("Priya", "प्रिया"), hindi=True, rounds=1)
        hotel = _one(SharedTask.objects.filter(assignee_user=self.pa), "hotel", "pune")
        self.ok(hotel is not None and hotel.due_date == self.day2, "Priya's hotel task is missing or on the wrong day")
        self.expect(self.say("Suresh ko bolo warehouse ka audit is hafte kara le"), action=("saved",), has=("Suresh", "सुरेश"), hindi=True)
        audit = _one(SharedTask.objects.filter(staff__isnull=False), "audit", "warehouse")
        self.ok(audit is not None and audit.staff.name == "Suresh Patel", "the warehouse audit did not reach Suresh Patel")
        self.expect(self.say("Nikki ko ye bhi bolo ki bank reconciliation bhi kar de"), action=("saved",), hindi=True)
        self.ok(_one(SharedTask.objects.filter(assignee_user=self.nikki), "bank", "reconcil") is not None, "Nikki's second task is missing")
        again = self.say("Nikki ko ye bhi bolo ki bank reconciliation bhi kar de")
        self.expect(again, hindi=True, brief=False, note="the same sentence again is done once (within seconds the same draft comes back; the live line keeps quiet)")
        self.ok(len([t for t, low in _titles(SharedTask.objects.filter(assignee_user=self.nikki)) if "bank" in low or "reconcil" in low]) == 1, "the repeated sentence saved a second task")
        before = Alert.objects.filter(recipient=self.nikki).count()
        self.expect(self.say(f"Nikki ko message karo ki {self.kal} 10 baje office aa jaye"), hindi=True, has=("Nikki", "निक्की"))
        self.ok(Message.objects.filter(sender=self.md).exists() or Alert.objects.filter(recipient=self.nikki).count() > before, "no message reached Nikki")
        self.expect(self.say(f"Nikki ko WhatsApp karo ki {self.kal} aa jaye"), hindi=True, has=("WhatsApp", "व्हाट्सऐप", "व्हाट्सएप", "वॉट्सऐप", "nahi", "नहीं"), note="WhatsApp is not set up here: an honest line")
        self.expect(self.say("Pooja ko bolo customer complaints ki list aaj bhej de"), action=("saved",), has=("Pooja", "पूजा"), hindi=True)
        pooja = _one(SharedTask.objects.filter(staff__isnull=False), "complaint")
        self.ok(pooja is not None and pooja.staff.name == "Pooja Mehra", "the complaints list did not reach Pooja Mehra")
        self.expect(self.say("Nikki ke dono task cancel kar do"), action=("saved",), hindi=True)
        self.ok(all(t.status == Status.CANCELLED for t in SharedTask.objects.filter(assignee_user=self.nikki)), "Nikki's two tasks were not both cancelled")
        self.done()

    def test_07_fillers_small_talk_and_language(self):
        self.diary()
        self.expect(self.say("okay"), silent=True)
        self.expect(self.say("hmm"), silent=True)
        self.expect(self.say("theek hai"), silent=True)
        # His rule, 10 Dec 2026: a greeting gets a warm reply like a person's, never silence, never "phir se boliye"
        d = self.say("hello")
        self.expect(d, lacks=("phir se boliye", "फिर से बोलिए", "Mehta", "vendor"), words=16, note="a greeting answered, not the day's items")
        self.ok(bool(d.get("spoken_reply")), "hello got silence")
        d = self.say("kaise ho")
        self.expect(d, hindi=True, lacks=("fine", "I'm", "I am"), words=16, note="one short Hinglish line, never English")
        self.expect(self.say("what do I have today"), english=True, has=("Mehta", "vendor", "Pune"), words=45)
        self.expect(self.say("aaj kya hai"), hindi=True, words=45)
        self.expect(self.say("kal..."), silent=True, note="a sentence cut off")
        self.expect(self.say("arey"), silent=True)
        d = self.say("thank you")
        self.ok("?" not in d.get("show", "") and len(d.get("show", "").split()) <= 6, f"thank you got a long line or a question: {d.get('show')!r}")
        self.done()

    def test_08_follow_ups_and_refs(self):
        self.diary()
        self.expect(self.say("Sharma ji wali meeting kab hai"), has=("10:30", "10.30", "साढ़े दस", "साढ़े 10", "10 30", "10"), hindi=True, rounds=1)
        self.expect(self.say("aur Mehta ji wali?"), has=("4", "16", "चार", "शाम"), hindi=True)
        self.expect(self.say("usko 5 baje kar do"), action=("saved",), hindi=True)
        self.ok(self.at(self.fresh(PrivateTask, id=self.mehta.id)) == time(17, 0), "the follow-up moved the wrong meeting (focus is Mehta ji)")
        self.ok(self.at(self.fresh(PrivateTask, id=self.sharma.id)) == time(10, 30), "Sharma ji's meeting moved too")
        self.expect(self.say(f"aur {self.parso}?"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट"), hindi=True)
        self.expect(self.say("us din 11 baje kya hai"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट"), hindi=True)
        self.expect(self.say("isko cancel kar do"), action=("saved",), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.site.id).status == Status.CANCELLED, "the site visit was not cancelled (focus moved to it)")
        self.expect(self.say("nahi nahi, wapas lo"), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.site.id).status == Status.OPEN, "undo did not bring the site visit back")
        self.expect(self.say("Sharma ji wali ka time batao"), has=("10:30", "10.30", "साढ़े दस", "साढ़े 10", "10"), hindi=True, words=12)
        self.done()

    def test_09_devanagari_transcripts_and_misheard_words(self):
        self.diary()
        self.expect(self.say("मेरे स्टॉक की लिस्ट दिखाओ"), lacks=("share", "शेयर", "market", "मार्केट", "stock market"), hindi=True, words=10,
                    note="'staff' heard as 'stock' is the app's word")
        self.expect(self.say("आज क्या क्या है"), has=("Mehta", "मेहता", "vendor", "वेंडर", "Pune", "पुणे"), hindi=True, words=45)
        self.expect(self.say(f"{'कल' if self.kal == 'kal' else self.kal} की पहली मीटिंग कितने बजे है"), has=("10:30", "10.30", "साढ़े दस", "साढ़े 10", "10"), hindi=True)
        self.expect(self.say(f"निक्की को बोलो {'कल' if self.kal == 'kal' else self.kal} तक जीएसटी फाइल कर दे"), action=("saved",), hindi=True, rounds=1)
        gst = _one(SharedTask.objects.filter(assignee_user=self.nikki), "gst", "जीएसटी")
        self.ok(gst is not None and gst.due_date == self.day1, "Nikki's GST task is missing or on the wrong day")
        self.ok(gst is not None and not lang_mod.DEVANAGARI.search(gst.title), f"the task title is in Devanagari: {getattr(gst, 'title', '')!r} (titles are Latin)")
        self.expect(self.say("शर्मा जी वाली मीटिंग 11 बजे कर दो"), action=("saved",), hindi=True)
        self.ok(self.at(self.fresh(PrivateTask, id=self.sharma.id)) == time(11, 0), "Sharma ji's meeting did not move to 11")
        d = self.say("मैता जी वाली मीटिंग कैंसल कर दो")
        self.expect(d, hindi=True, note="Mehta heard as मैता; the meeting, not today's call")
        if "?" in d.get("show", ""):
            self.expect(self.say("कल वाली मीटिंग" if self.kal == "kal" else f"{self.kal} वाली मीटिंग"), hindi=True)
        self.ok(self.fresh(PrivateTask, id=self.mehta.id).status == Status.CANCELLED, "Mehta ji's meeting was not cancelled")
        self.expect(self.say(f"{'परसों' if self.parso == 'parso' else self.parso} 4 बजे डेंटिस्ट का रिमाइंडर लगा दो"), action=("saved",), hindi=True, rounds=1)
        dentist = _one(PrivateTask.objects.filter(owner=self.md), "dentist", "डेंटिस्ट")
        self.ok(dentist is not None and dentist.due_date == self.day2 and self.at(dentist) == time(16, 0), "the dentist reminder is missing or mistimed")
        self.ok(dentist is not None and not lang_mod.DEVANAGARI.search(dentist.title), f"the reminder title is in Devanagari: {getattr(dentist, 'title', '')!r}")
        self.expect(self.say("सुरेश को बोलो स्टोर का स्टॉक चेक कर ले"), action=("saved",), hindi=True, note="here stock IS stock")
        stock = _one(SharedTask.objects.filter(staff__isnull=False), "stock", "store")
        self.ok(stock is not None and stock.staff.name == "Suresh Patel", "the stock check did not reach Suresh Patel")
        self.done()

    def test_10_short_answers(self):
        self.diary()
        self.nikki_task("Reconcile the bank statement")
        self.expect(self.say("staff list dikhao"), hindi=True, words=10, lacks=("Ramesh", "Suresh", "Neha"), note="'Ye rahi.' with the card, never the names")
        self.expect(self.say("Nikki ke baare mein batao"), has=("Accountant", "अकाउंटेंट", "अकाउंटैंट", "accounts", "अकाउंट्स", "एकाउंटेंट", "executive", "एग्ज़िक्यूटिव"),
                    lacks=("bank", "बैंक"), hindi=True, words=18, note="who she is in one line; her work only when asked")
        self.expect(self.say("aaj kitne kaam hain"), has=tuple("0123456789") + ("एक", "दो", "तीन", "चार"), hindi=True, words=16)
        self.expect(self.say(f"{self.kal} kitni meetings"), has=("2", "दो", "do"), hindi=True, words=10)
        self.expect(self.say("Sharma ji wali kab hai"), has=("10:30", "10.30", "साढ़े दस", "साढ़े 10", "10"), hindi=True, words=12)
        self.expect(self.say("Nikki ka kaam kab tak ka hai"), hindi=True, words=15)
        self.done()

    def test_11_corrections_and_memory(self):
        self.diary()
        self.expect(self.say("Sharma ji wali meeting 11 baje kar do"), action=("saved",), hindi=True)
        self.ok(self.at(self.fresh(PrivateTask, id=self.sharma.id)) == time(11, 0), "Sharma ji's meeting did not move to 11")
        self.expect(self.say("galat, Mehta ji wali ko 11 karna tha, Sharma ji wali wapas 10:30 kar do"), action=("saved",), hindi=True)
        self.ok(self.at(self.fresh(PrivateTask, id=self.mehta.id)) == time(11, 0), "the correction did not move Mehta ji to 11")
        self.ok(self.at(self.fresh(PrivateTask, id=self.sharma.id)) == time(10, 30), "the correction did not put Sharma ji back at 10:30")
        self.expect(self.say("yaad rakho, Sharma ji matlab Sharma Traders ke Sharma ji"), hindi=True)
        self.ok(any("sharma" in m.text.lower() for m in Memory.objects.filter(owner=self.md)), "the fact about Sharma ji was not remembered")
        self.expect(self.say("Sharma ji kaun hai"), has=("Traders", "ट्रेडर्स", "ट्रेडर"), hindi=True, words=15)
        self.done()

    def test_12_day_words_by_tense(self):
        self.diary()
        if self.kal == "kal":
            self.expect(self.say("kal ki meeting kaisi rahi"), lacks=("Sharma", "शर्मा", "Mehta", "मेहता"), hindi=True,
                        note="past tense: yesterday, when there was no meeting")
            self.expect(self.say("kal ki meeting kab hai"), has=("Sharma", "शर्मा", "10"), hindi=True, note="ahead: tomorrow")
        self.expect(self.say("beete hue kal kya tha"), has=("deck", "डेक", "board", "बोर्ड"), hindi=True)
        self.expect(self.say(f"{self.day2.strftime('%A')} ko kya hai"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट"), hindi=True)
        now = tu.now_local()
        if now.hour < 21:
            self.expect(self.say("aaj raat 10 baje yaad dilana ki dawai leni hai"), action=("saved",), hindi=True, rounds=1)
            dawai = _one(PrivateTask.objects.filter(owner=self.md), "dawai", "medicine", "दवाई")
            self.ok(dawai is not None and dawai.due_date == self.today and self.at(dawai) == time(22, 0), "the 10 PM reminder is not tonight at 22:00")
        self.expect(self.say(f"{self.parso} ki meeting kitne baje hai"), has=("11", "ग्यारह"), hindi=True)
        self.done()

    def test_13_english_sentences(self):
        self.diary()
        self.nikki_task("Reconcile the bank statement")
        self.expect(self.say("what's on tomorrow" if self.kal == "kal" else f"what's on {self.kal}"), english=True, has=("Sharma", "Mehta"), words=45)
        self.expect(self.say("move the Sharma meeting to 11"), english=True, action=("saved",))
        self.ok(self.at(self.fresh(PrivateTask, id=self.sharma.id)) == time(11, 0), "the Sharma meeting did not move to 11")
        self.expect(self.say("cancel Mehta's meeting"), english=True, action=("saved",))
        self.ok(self.fresh(PrivateTask, id=self.mehta.id).status == Status.CANCELLED, "Mehta's meeting was not cancelled")
        self.expect(self.say(f"tell Nikki to file the GST return by {'tomorrow' if self.kal == 'kal' else self.kal}"), english=True, action=("saved",), has=("Nikki",), rounds=1)
        self.ok(_one(SharedTask.objects.filter(assignee_user=self.nikki), "gst") is not None, "Nikki's GST task is missing")
        self.expect(self.say(f"remind me at 4 pm {'the day after tomorrow' if self.parso == 'parso' else 'on ' + self.parso} about the dentist"), english=True, action=("saved",), rounds=1)
        dentist = _one(PrivateTask.objects.filter(owner=self.md), "dentist")
        self.ok(dentist is not None and dentist.due_date == self.day2 and self.at(dentist) == time(16, 0), "the dentist reminder is missing or mistimed")
        self.expect(self.say("who is on leave"), english=True, has=("Nikki",))
        self.expect(self.say("how many tasks does Nikki have"), english=True, has=("2", "two"), words=12)
        self.expect(self.say("mark the Pune vendor payment done"), english=True, action=("saved",))
        self.ok(self.fresh(PrivateTask, id=self.vendor.id).status == Status.COMPLETED, "the vendor payment was not marked done")
        self.expect(self.say("undo"), english=True)
        self.ok(self.fresh(PrivateTask, id=self.vendor.id).status == Status.OPEN, "undo did not reopen the vendor payment")
        self.expect(self.say("what's late"), english=True, has=("deck", "board"))
        self.done()

    def test_14_lists_and_cards(self):
        self.diary()
        self.nikki_task("Reconcile the bank statement")
        self.expect(self.say("pending dikhao"), hindi=True, words=8)
        self.expect(self.say("late wale dikhao"), hindi=True, words=8)
        self.expect(self.say("Nikki ke tasks dikhao"), hindi=True, words=20, note="one task is named")
        self.expect(self.say("Farmhouse ke tasks dikhao"), has=("Farmhouse", "फार्महाउस", "फ़ार्महाउस", "site", "साइट", "ये रही", "ये रहा", "ye rahi", "1", "एक"), hindi=True, words=20,
                    note="the site visit is filed under Farmhouse and carries the word in its title")
        self.expect(self.say("aane wale din dikhao"), hindi=True, words=8)
        self.expect(self.say("sab dikhao"), hindi=True, words=8)
        self.done()
