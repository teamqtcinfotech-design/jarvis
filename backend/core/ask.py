"""The answer path (24 Nov 2026): a question about anything the app knows is answered in ONE exact sentence.

How it works: the strongest model gets the question with the whole picture (the clock, the last turns, the item
JARVIS last spoke about) and a set of read-only lookups it can call on the server, as many as it needs in one go:
the diary for a day, what is next, free time, a person from everywhere, what is waiting, one item, a search by
words, a panel report, the counts. The server fetches the facts and does every count and every bit of clock maths;
the model reads the facts and the question and answers only what was asked, then names the items it spoke about,
which become the cursor for "isko", "iske baad", "isse pehle". Nothing here changes data.

When the model cannot be reached, the caller falls back to the fixed templates (core.datacards), so a question
is never left unanswered.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta

import anthropic
from django.conf import settings
from django.utils import timezone

from . import ai_brain, ai_usage, brains, datacards, memory, scheduling, services
from . import timeutils as tu
from .taskpanel.client import get_client as tp_client
from .models import AiUsage, Alert, Contact, Memory, StaffMember, Status, User

log = logging.getLogger("jarvis.ask")

MAX_ROUNDS = 6            # lookups the model may chain for one question (several per round)
TOOL_RESULT_CHARS = 12000  # one lookup's facts, cut (the model asks again, narrower, if it needs more)
LATE_SHOWN = 12            # late items listed with today's diary; the rest are a count (the overdue lookup has them all)
# "Dikhao", "list", "table": he wants the card, which the fixed templates draw; the answer path is for questions.
LIST_WORDS = re.compile(r"\b(dikhao|dikha do|dikhaao|dikhana|list|table|chart|graph|sab batao|sabhi batao|show me (?:the |all )?(?:list|table))\b"
                        r"|दिखाओ|लिस्ट|टेबल", re.IGNORECASE)

ASK_SYSTEM_PROMPT = """You are JARVIS, the personal assistant of {reader} (addressed as "{address}", in Hindi "{address_hi}"). The speaker asks about their own work, diary, team, messages, alerts, memories and the company panel. You answer from FACTS ONLY, which you fetch with the tools: call as many as the question needs, several in one go when they do not depend on each other. Never answer from memory or guess.

THE ANSWER
- ONE sentence (two at most) that says exactly what was asked, nothing more: the name of the one item when one item is asked ("meri agli meeting kaunsi hai" -> "Sharma ji ke saath, kal 10:30 baje."), the number alone when a number is asked ("kitni meetings" -> "Teen."), yes or no FIRST when it is a yes-or-no question, followed by at most ONE nearby fact, the next thing after that time, never what came before it ("12 baje koi meeting hai?" -> "Nahi, 12 baje kuch nahi hai; agli 4 baje Mehta ji ke saath hai."). Short beats complete: the speaker asks again if they want more.
- Never a list unless the speaker asked for one ("sab batao", "kaun kaun se"); then at most five, in one breath.
- "Next" / "agla" = the first item after NOW in time order. "Iske baad" / "isse pehle" / "isko" / "ye" / "wo" = relative to last_list.items and last_list.cursor in the context (the item JARVIS last spoke about); use the item tool on that id when you need its details.
- Numbers and times come from the tools: never count items yourself, never add up minutes yourself, never work out "how long till" yourself; the tools give counts, minutes and "in N minutes". Totals are in the diary already added up (meeting_time, task_time, free_time): "kitna time meetings mein jaayega" is answered with that total in hours and minutes ("Kal 3 ghante 30 minute meetings mein jaayenge."), never item by item. Every item carries its minutes; never say an item has no time when the facts give a start or minutes.
- "Pehla" / "doosra" / "teesra" / "aakhri" = that place in last_list.items (the list of the last answer, in the order it was given). When your answer counts several things (messages, tasks, approvals), put ALL their ids in "about" in the order you would read them, so the next "pehla kya hai" or "doosra padho" points at the right one.
- When the facts do not contain the answer, say exactly what is missing, in the same specific words ("12 baje ki koi meeting nahi hai.", "Mansi naam ka koi staff ya team member nahi mila.", "Himanshu ki taraf se aaj kuch nahi aaya."). Never say "samajh nahi aaya", never ask the speaker to repeat.
- Language: say_en follows the speaker's own way (English when they wrote English, Hinglish in Roman letters when they spoke Hinglish). say_hi is the same sentence in Devanagari for the Hindi voice. Keep names and titles as they are.
- The address ("{address}") at most once, and only in a question or a greeting; never "Ji Sir", never "Okay Sir", never filler.
- A person: who they are (job, department), then only what was asked (their open work, what they sent, leave). Everything a tool returns about them is allowed; nothing is private except the speaker's own personal items, which the tools already handle.
- "Staff" means the company's staff panel (the staff tool: the whole company, by department); "team" means only the few with JARVIS accounts (in the context). "Kitne staff hain" is answered from the staff tool, never from the team list.
- <memory> (when present) holds what JARVIS knows about the speaker for good: who people are to them, how they like things done, habits, corrections. Use it to understand the question (who "Mehta ji" is, which "Sharma ji wali" is meant); items, counts and times still come from the tools.
- NOT A QUESTION: when the speaker is telling you to DO something (give work to someone: "X ko bolo…", "X ko task do", send a message, set or move a meeting, change, complete or cancel an item, set a reminder), or asks whether you can do such a thing, do not answer and never say you cannot: reply with exactly {{"do": true}} and nothing else. JARVIS can give work to anyone on the team or in the staff directory, send messages and change the diary; the part of JARVIS that does it takes over.

OUTPUT
After the tools, reply with ONLY a JSON object, no other text:
{{"say_en": "...", "say_hi": "...", "about": ["id", ...], "show": "", "show_params": {{}}}}
- about: the ids of the items you spoke about, in the order spoken; the first one is what "isko" / "iske baad" will mean next. Empty when you spoke about none.
- show: a card kind ONLY when the speaker asked to see something laid out (today, upcoming, tasks, late, pending, alerts, people, person, panel, messages); otherwise "". show_params: the filters for it ({{"who": "Nikki"}}, {{"types": ["MEETING"]}}, {{"group": "partners", "words": "Pune"}}), else {{}}.
"""

TOOLS = [
    {"name": "diary", "description": "The speaker's own diary for one day or a few days from one: every item with its time, kind, status and who it is for, the free windows inside office hours, and (for today) the current time. Use for 'what is at 10', 'am I free at 4', 'kal kya hai', 'is hafte'.",
     "input_schema": {"type": "object", "properties": {
         "day": {"type": "string", "description": "today, tomorrow, day after, yesterday, a weekday name, or YYYY-MM-DD"},
         "days": {"type": "integer", "description": "how many days from that day (1-7), default 1"}}, "required": ["day"]}},
    {"name": "next_up", "description": "What is next by the clock from now: the first N timed items ahead (today and later), each with 'in_minutes'. Use for 'agli meeting', 'next kya hai', 'uske baad kya'.",
     "input_schema": {"type": "object", "properties": {
         "count": {"type": "integer", "description": "1-5, default 1"},
         "kinds": {"type": "array", "items": {"type": "string", "enum": ["MEETING", "CALL", "TASK", "PAYMENT", "FOLLOW_UP", "APPROVAL"]}, "description": "only these kinds; empty = everything timed"},
         "after_id": {"type": "string", "description": "start after this item instead of now (for 'iske baad kya')"}}}},
    {"name": "person", "description": "Everything known about one person on the team or in the staff directory: who they are (department, phone, email), their open work (count, late count, the first few, each with the day it was given), what they sent the speaker lately, leave, and anything the speaker told JARVIS to remember about them.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "waiting", "description": "What is waiting for the speaker (alerts): messages, tasks given, meetings set, approvals, requests, updates; narrowed by kind, sender, words, state (unseen / seen / waiting / approved / declined) or a span (minutes, or a day). With nothing about when: everything still waiting from recent days.",
     "input_schema": {"type": "object", "properties": {
         "types": {"type": "array", "items": {"type": "string", "enum": ["MESSAGE", "TASK", "MEETING", "APPROVAL", "REQUEST", "UPDATE"]}},
         "who": {"type": "string", "description": "the sender's name"},
         "words": {"type": "string", "description": "words from the title or message"},
         "state": {"type": "string", "enum": ["", "unseen", "seen", "waiting", "approved", "declined"]},
         "minutes": {"type": "integer", "description": "the last N minutes"},
         "day": {"type": "string", "description": "today, yesterday or YYYY-MM-DD"}}}},
    {"name": "item", "description": "One item in full by its id: title, kind, when, who gave it and the day it was given, who it is for, notes, steps, status, promise.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "search", "description": "Find by words across everything: tasks and meetings (any list the speaker may see), alerts and messages of the last 30 days, contacts, memories, the team and the staff directory.",
     "input_schema": {"type": "object", "properties": {"words": {"type": "string"}}, "required": ["words"]}},
    {"name": "panel", "description": "The company panel's records (MD only, view only). Reports: " + ", ".join(k for k, _l, _a in datacards._PANEL_KINDS) + " (sub-franchises = house_franchises, their partners = house_partners, partners under a franchise = partner_franchise); narrowed by words (a name, an ID, a city) and a period. With filters or count_only the PANEL COUNTS for you ('kitne partners inactive hain' = report partners, filters {account_status: inactive}) and returns the total: never count rows yourself (a page holds 20 of thousands). Accepted so far: partners account_status active|inactive, payment_status active|pending|closed|none; franchises account_status active|inactive, agreement_status pending, login_status never. KYC and documents are never served by the panel: say so plainly when asked. person_tasks = one staff member's panel tasks (words = their name), each with the day it was given; the person tool gives the same and more.",  # noqa: SLF001 — the one list of report kinds
     "input_schema": {"type": "object", "properties": {
         "report": {"type": "string"}, "words": {"type": "string"},
         "from": {"type": "string", "description": "YYYY-MM-DD"}, "to": {"type": "string", "description": "YYYY-MM-DD"},
         "count_only": {"type": "boolean", "description": "true = only the total under the filters, no rows"},
         "filters": {"type": "object", "description": "the panel's own filters: account_status, payment_status, agreement_status, login_status, email_status, kyc_status, record_status", "additionalProperties": {"type": "string"}}},
         "required": ["report"]}},
    {"name": "counts", "description": "How much is open on the speaker's list (total, late, due today, later or undated; official and personal for the MD), what they are waiting on from others, and (MD) how much open work each team member holds.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "staff", "description": "The company's STAFF, which is also the team ('meri team', 'mere log'): everyone in the staff panel (the staff directory) plus the few with JARVIS accounts (the PA, under department Team), with department, level, leave and open panel tasks, counted by department. Use for 'kitne staff hain', 'staff mein kaun kaun hai', 'team mein kaun hai', 'Accounts mein kaun hai', 'kaun chhutti par hai'.",
     "input_schema": {"type": "object", "properties": {"department": {"type": "string", "description": "only this department, else everyone"}}}},
    {"name": "team", "description": "How the team is doing: for each person on the staff, their open work, late work, and what they finished today and in the last 7 days, with totals; the most late first. Use for 'team ki progress', 'kaun peeche hai', 'staff ka kaam kaisa chal raha hai', 'is hafte kisne kitna kiya', 'accounts team kaisi chal rahi hai'.",
     "input_schema": {"type": "object", "properties": {"department": {"type": "string", "description": "only this department, else everyone"}}}},
    {"name": "past_talks", "description": "The diary of past conversations with the speaker, older than the week in <recent_talks> too: what was talked about, decided and left open, newest first. Use for 'pichle mahine Mehta ji ke baare mein kya baat hui thi', 'humne GST pe kab discuss kiya tha'.",
     "input_schema": {"type": "object", "properties": {"words": {"type": "string", "description": "a person or subject ('Mehta ji', 'GST'); '' for all"},
                                                       "date_from": {"type": "string", "description": "YYYY-MM-DD, or ''"},
                                                       "date_to": {"type": "string", "description": "YYYY-MM-DD, or ''"}}}},
]

_DAY_WORDS = {"today": 0, "aaj": 0, "tomorrow": 1, "kal": 1, "day after": 2, "day after tomorrow": 2, "parso": 2,
              "yesterday": -1, "beete hue kal": -1, "beeta hua kal": -1, "pichhla kal": -1, "pichla kal": -1, "bita kal": -1,
              "kal jo gaya": -1, "day before yesterday": -2, "parso jo gaya": -2, "beete hue parso": -2}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _day_of(word: str, today: date) -> date | None:
    low = " ".join((word or "today").lower().split())
    if low in _DAY_WORDS:
        return today + timedelta(days=_DAY_WORDS[low])
    if low in _WEEKDAYS:
        ahead = (_WEEKDAYS.index(low) - today.weekday()) % 7
        return today + timedelta(days=ahead)
    try:
        return date.fromisoformat(low[:10])
    except ValueError:
        return None


def _local(iso: str | None):
    if not iso:
        return None
    try:
        return tu.to_local(datetime.fromisoformat(iso))
    except (TypeError, ValueError):
        return None


class _Facts:
    """The speaker's data, fetched once per question and read by every lookup."""

    def __init__(self, user, include_private: bool):
        self.user = user
        self.include_private = include_private
        self.now = tu.now_local()
        self.today = self.now.date()
        self._dash = None
        self.known: dict[str, dict] = {}   # id -> item, for the cursor
        self.person_named = ""             # the person a lookup was about (for "she" / "uska" next)

    @property
    def dash(self) -> dict:
        if self._dash is None:
            self._dash = services.dashboard(self.user)
        return self._dash

    def keep(self, item: dict) -> bool:
        return self.include_private or item.get("scope") != "private"

    def own(self) -> list[dict]:
        d = self.dash
        return [i for i in d["overdue"] + d["today"] + d["upcoming"] + d["anytime"] if self.keep(i)]

    def everything(self) -> list[dict]:
        d = self.dash
        seen, out = set(), []
        for i in self.own() + list(d.get("given_tasks") or []) + list(d.get("delegated") or []) + list(d.get("team_tasks") or []) \
                + list(d.get("pa_tasks") or []) + list(d.get("mg_tasks") or []) + list(d.get("md_tasks") or []):
            key = (i.get("scope"), i.get("id"))
            if key in seen or not self.keep(i):
                continue
            seen.add(key)
            out.append(i)
        return out

    def brief(self, i: dict) -> dict:
        start = _local(i.get("scheduled_start") or i.get("due_at"))
        out = {"id": i["id"], "title": i["title"], "kind": i["kind"], "priority": i["priority"], "status": i["status"],
               "when": i.get("due_label") or "", "overdue": bool(i.get("overdue"))}
        if start:
            out["start"] = start.strftime("%Y-%m-%d %H:%M")
            out["in_minutes"] = int((start - self.now).total_seconds() // 60)
        end = _local(i.get("scheduled_end"))
        if end:
            out["end"] = end.strftime("%H:%M")
        # Every item has its minutes (its own estimate, else its kind's usual length), so totals never need a guess.
        if end and start:
            out["minutes"] = max(0, int((end - start).total_seconds() // 60))
        else:
            out["minutes"] = scheduling.minutes_for(i.get("kind"), i.get("estimated_minutes"))
        a = i.get("assignee") or {}
        if a.get("staff_name"):
            out["for"] = a["staff_name"]
        if i.get("created_by"):
            out["from"] = i["created_by"]
        made = _local(i.get("created_at"))
        if made:
            out["given"] = made.strftime("%Y-%m-%d")  # the day it was created or sent: "kab diya tha" (his test, 28 Nov 2026)
        if i.get("amount_label"):
            out["amount"] = i["amount_label"]
        if i.get("scope") == "private":
            out["personal"] = True
        self.known[str(i["id"])] = i
        return out


# ------------------------------------------------------------------ the lookups
def _diary(f: _Facts, a: dict) -> dict:
    day = _day_of(str(a.get("day") or "today"), f.today)
    if day is None:
        return {"error": "day not understood"}
    days = max(1, min(int(a.get("days") or 1), 7))
    prefs = services.get_prefs(f.user)
    out = {"now": f.now.strftime("%Y-%m-%d %H:%M"), "days": []}
    for n in range(days):
        d = day + timedelta(days=n)
        items, late = [], []
        for i in f.own():
            start = _local(i.get("scheduled_start") or i.get("due_at"))
            on = start.date() if start else (date.fromisoformat(i["due_date"]) if i.get("due_date") else None)
            if on == d:
                items.append(f.brief(i))
            elif d == f.today and i.get("overdue"):
                late.append(f.brief(i))
        items.sort(key=lambda b: (b.get("start") or "9999", b["title"]))
        # The late items ride along with today, the newest first, but only so many: with 76 of them the block hit its
        # 12,000-character cap on every turn and every reply waited on it (30 Nov 2026); the rest are a count and a tool away.
        late.sort(key=lambda b: (str(b.get("start") or b.get("due") or b.get("date") or ""), b["title"]), reverse=True)
        items += late[:LATE_SHOWN]
        office_start, office_end = scheduling.office_hours(prefs, d)
        free = []
        if not scheduling.is_off_day(prefs, d):
            cursor = max(office_start, f.now) if d == f.today else office_start
            for span in scheduling.busy_on(f.user, d, prefs):
                # The diary's spans come from the database in UTC: read in local time, or 11:15 was written "05:45"
                # and the free window said "free until पौने 6" (11 Dec 2026).
                start, end = tu.to_local(span["start"]), tu.to_local(span["end"])
                if start > cursor + timedelta(minutes=15):
                    free.append({"from": cursor.strftime("%H:%M"), "to": start.strftime("%H:%M"),
                                 "minutes": int((start - cursor).total_seconds() // 60)})
                cursor = max(cursor, end)
            if office_end > cursor + timedelta(minutes=15):
                free.append({"from": cursor.strftime("%H:%M"), "to": office_end.strftime("%H:%M"),
                             "minutes": int((office_end - cursor).total_seconds() // 60)})
        meeting_minutes = sum(b["minutes"] for b in items if b["kind"] in ("MEETING", "CALL"))
        task_minutes = sum(b["minutes"] for b in items if b["kind"] not in ("MEETING", "CALL"))
        out["days"].append({"day": d.isoformat(), "weekday": d.strftime("%A"), "items": items, "count": len(items),
                            **({"overdue_count": len(late), "overdue_shown": min(len(late), LATE_SHOWN),
                                "overdue_note": f"{len(late) - LATE_SHOWN} more late items are not listed here (the overdue lookup has them all)"
                                if len(late) > LATE_SHOWN else ""} if late else {}),
                            "meetings": sum(1 for b in items if b["kind"] in ("MEETING", "CALL")),
                            "tasks": sum(1 for b in items if b["kind"] not in ("MEETING", "CALL")),
                            "timed": sum(1 for b in items if b.get("start")), "untimed": sum(1 for b in items if not b.get("start")),
                            # The totals, already added up: "kitna time meetings mein jaayega" is read, never computed.
                            "meeting_minutes": meeting_minutes, "meeting_time": _hours(meeting_minutes),
                            "task_minutes": task_minutes, "task_time": _hours(task_minutes),
                            "office_hours": f"{office_start:%H:%M}-{office_end:%H:%M}", "free": free,
                            "free_minutes": sum(w["minutes"] for w in free), "free_time": _hours(sum(w["minutes"] for w in free)),
                            "off_day": scheduling.is_off_day(prefs, d)})
    return out


def _hours(minutes: int) -> str:
    """"3 h 30 min" / "45 min" / "0 min": the way a total is said."""
    h, m = divmod(max(0, int(minutes)), 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def _next_up(f: _Facts, a: dict) -> dict:
    count = max(1, min(int(a.get("count") or 1), 5))
    kinds = {k for k in (a.get("kinds") or []) if isinstance(k, str)}
    timed = []
    for i in f.own():
        start = _local(i.get("scheduled_start") or i.get("due_at"))
        if start is None or i["status"] in (Status.COMPLETED, Status.CANCELLED):
            continue
        if kinds and i["kind"] not in kinds:
            continue
        timed.append((start, i))
    timed.sort(key=lambda p: p[0])
    floor = f.now - timedelta(minutes=5)
    after = str(a.get("after_id") or "")
    if after:
        at = next((s for s, i in timed if str(i["id"]) == after), None)
        if at is not None:
            floor = at + timedelta(seconds=1)
    ahead = [f.brief(i) for s, i in timed if s >= floor][:count]
    return {"now": f.now.strftime("%Y-%m-%d %H:%M"), "items": ahead, "count": len(ahead)}


def _person(f: _Facts, a: dict) -> dict:
    name = " ".join(str(a.get("name") or "").split())
    if not name:
        return {"error": "no name"}
    out: dict = {"asked": name, "found": []}
    found = services.find_people(name, exclude=None)
    for u in found.get("people") or []:
        work = [i for i in f.everything() if (i.get("assignee") or {}).get("user_id") == u.id and i["status"] not in (Status.COMPLETED, Status.CANCELLED)]
        work.sort(key=lambda i: (not i.get("overdue"), i.get("due_at") or i.get("due_date") or "9999"))
        since = timezone.now() - timedelta(days=7)
        sent = list(Alert.objects.filter(recipient=f.user, sender=u, created_at__gte=since).order_by("-created_at")[:5])
        unseen = Alert.objects.filter(recipient=f.user, sender=u, acknowledged_at__isnull=True, seen_at__isnull=True).count()
        entry = {"name": u.spoken_name, "role": services.role_label(u), "title": u.title_label, "department": u.department or "",
                 "open_work": len(work), "late_work": sum(1 for i in work if i.get("overdue")),
                 "work": [f.brief(i) for i in work[:6]],
                 "sent_to_speaker_last_7_days": len(sent), "unseen_from_them": unseen,
                 "latest_from_them": [{"what": al.title, "when": tu.to_local(al.created_at).strftime("%Y-%m-%d %H:%M")} for al in sent[:3]]}
        if getattr(u, "on_leave", None):
            entry["on_leave"] = True
        out["found"].append(entry)
        f.person_named = u.spoken_name
    for s in StaffMember.objects.filter(active=True, name__icontains=name.split()[0])[:5]:
        given = [i for i in f.dash.get("delegated") or [] if (i.get("assignee") or {}).get("staff_id") == s.id and i["status"] not in (Status.COMPLETED, Status.CANCELLED)]
        entry = {"name": s.name, "where": "staff directory (company panel)", "department": s.department,
                 "designation": s.designation or s.level, "phone": s.phone or "", "email": s.email or "", "on_leave": s.on_leave,
                 "leave_until": s.leave_until.isoformat() if s.leave_until else "",
                 "open_tasks_in_panel": s.open_tasks, "given_by_speaker_through_jarvis_open": len(given),
                 "given_through_jarvis": [f.brief(i) for i in given[:5]]}
        # Their tasks as the panel holds them now (titles, status, who gave them), whoever gave them and from
        # wherever: the panel is the one record (his live test, 25 Nov 2026: "what are those?" must name them).
        client = tp_client()
        if hasattr(client, "person_tasks") and _panel_down():
            entry["panel_tasks_error"] = "the panel refused this server a moment ago; its tasks are not read again yet"
        elif hasattr(client, "person_tasks"):
            try:
                rows = [t for t in client.person_tasks(s.external_id, status="all") if t.get("status") != "done"]
                entry["panel_tasks"] = [_panel_task(t) for t in rows[:10]]
                entry["open_tasks_in_panel"] = len(rows)
            except Exception as exc:  # noqa: BLE001 — the panel is another server; its failure is a fact for the model
                _note_panel_failure()
                entry["panel_tasks_error"] = f"the panel could not be read: {type(exc).__name__}"
        out["found"].append(entry)
        f.person_named = f.person_named or s.name
    out["contacts"] = _contacts_named(f, name)
    out["memories"] = _memories_about(f, name)
    if not out["found"] and not out["contacts"] and not out["memories"]:
        out["note"] = "nobody by that name on the team, in the staff directory, in contacts or in memories"
    return out


def _contact_fact(c: Contact) -> dict:
    """A saved contact as a fact for the model: who they are and the number he gave for them (1 Dec 2026: the lookups
    named the contact but never carried the number, so "Aakash ka number" had nothing to say)."""
    fact = {"name": c.name, "who": c.note, "number": services.contact_item(c)["phone_shown"] or ""}
    if not fact["number"]:
        fact["note"] = "no number saved for this contact ('Aakash ka number 98765 43210 hai' saves one)"
    return fact


def _contacts_named(f: _Facts, name: str) -> list[dict]:
    """The speaker's saved contacts this name means. Names are encrypted at rest: matched here, in Python, by how
    they sound in either script (evidence.names_match), never with a database filter (which can match nothing)."""
    from . import evidence  # noqa: PLC0415 — evidence builds on this module

    found = []
    for c in Contact.objects.filter(owner=f.user)[:services.CONTACT_LIMIT]:
        if evidence.names_match(name, c.name):
            found.append(_contact_fact(c))
            f.person_named = f.person_named or c.name
    return found[:3]


def _memories_about(f: _Facts, name: str) -> list[str]:
    """What the speaker told JARVIS to remember about this name (memories are encrypted too: matched in Python)."""
    from . import evidence  # noqa: PLC0415

    words = {w for w in (evidence.latin(p) for p in re.findall(r"[\wऀ-ॿ]+", name.lower())) if len(w) >= 3}
    words |= {p for p in re.findall(r"[\wऀ-ॿ]+", name.lower()) if len(p) >= 3}
    if not words:
        return []
    return [m.text for m in Memory.objects.filter(owner=f.user)[:300] if any(w in m.text.lower() for w in words)][:5]


def _waiting(f: _Facts, a: dict) -> dict:
    params: dict = {}
    types = [t for t in (a.get("types") or []) if isinstance(t, str)]
    if types:
        params["types"] = types
    if a.get("who"):
        params["who"] = str(a["who"])
    if a.get("words"):
        params["words"] = str(a["words"])
    if a.get("state"):
        params["filter"] = str(a["state"])
    if a.get("minutes"):
        params["minutes"] = int(a["minutes"])
    if a.get("day"):
        d = _day_of(str(a["day"]), f.today)
        if d:
            params["from"] = params["to"] = d.isoformat()
    view = datacards.build(f.user, "alerts", f.include_private, params=params) or {}
    rows = view.get("rows") or []
    items = []
    for n, r in enumerate(rows[:30]):
        rid = str(r.get("id") or f"alert-{n}")
        # Kept as something the cursor can point at: "pehla kya hai", "doosra padho" after a count of messages.
        f.known[rid] = {"id": rid, "title": r.get("title") or "", "scope": "alert", "kind": r.get("kind")}
        items.append({"id": rid, "what": r.get("kind"), "title": r.get("title"), "from": r.get("who"),
                      "state": r.get("status"), "when": f"{r.get('day')} {r.get('when')}".strip(), "amount": r.get("amount") or ""})
    return {"count": len(rows), "by_kind": {s["label"]: s["value"] for s in view.get("stats") or []},
            "items": items, "order": "newest first", "jarvis_summary": view.get("summary") or ""}


def _item(f: _Facts, a: dict) -> dict:
    wanted = str(a.get("id") or "")
    for i in f.everything():
        if str(i["id"]) == wanted:
            b = f.brief(i)
            b.update({"notes": (i.get("notes") or i.get("description") or "")[:600],
                      "steps": [s.get("text") for s in (i.get("steps") or []) if not s.get("done")][:10],
                      "section": i.get("section") or "", "origin": i.get("origin") or "",
                      "promise": i.get("promise_label") or "", "repeats": i.get("repeat_label") or "",
                      "due_date": i.get("due_date") or "", "scope": i.get("scope")})
            return b
    return {"error": "no item with that id among what the speaker may see"}


def _search(f: _Facts, a: dict) -> dict:
    from . import evidence  # noqa: PLC0415 — evidence builds on this module
    # Titles are Latin ("Site visit – Farmhouse"): a word searched in Devanagari ("फार्महाउस") is written out first
    # (29 Nov 2026: the bank's "Farmhouse ke tasks dikhao" came back "koi task nahi mila" after a search found nothing).
    words = [evidence.latin(w) for w in re.findall(r"[\wऀ-ॿ]+", str(a.get("words") or "").lower()) if len(w) > 2]
    if not words:
        return {"error": "no words"}

    def hit(text: str) -> bool:
        low = (text or "").lower()
        return any(w in low for w in words)

    def near(text: str) -> bool:
        """A title or a name: the word as written, or one that sounds the same (Mehta heard as "maita", 29 Nov 2026)."""
        if hit(text):
            return True
        heard = {evidence.sounds(w) for w in words if len(w) >= 4}
        return bool(heard) and any(evidence.sounds(tok) in heard for tok in re.findall(r"[a-z]+", (text or "").lower()) if len(tok) >= 4)

    items = [f.brief(i) for i in f.everything() if near(i.get("title", "")) or hit(i.get("description") or i.get("notes") or "")][:15]
    since = timezone.now() - timedelta(days=30)
    alerts = [{"id": str(al.id), "what": al.kind, "title": al.title, "body": (al.body or "")[:160],
               "from": al.sender.spoken_name if al.sender_id else "JARVIS", "when": tu.to_local(al.created_at).strftime("%Y-%m-%d %H:%M"),
               "seen": bool(al.seen_at or al.acknowledged_at)}
              for al in Alert.objects.filter(recipient=f.user, created_at__gte=since).select_related("sender").order_by("-created_at")[:400]
              if hit(al.title) or hit(al.body)][:10]
    people = [{"name": u.spoken_name, "title": u.title_label, "department": u.department or ""} for u in services.team() if near(u.spoken_name) or hit(u.title_label or "")]
    staff = [{"name": s.name, "department": s.department, "designation": s.designation} for s in StaffMember.objects.filter(active=True) if near(s.name) or hit(s.department) or hit(s.designation)][:10]
    contacts = [_contact_fact(c) for c in Contact.objects.filter(owner=f.user)[:services.CONTACT_LIMIT] if near(c.name) or hit(c.note)][:5]
    memories = [m.text for m in Memory.objects.filter(owner=f.user) if hit(m.text)][:5]
    return {"items": items, "alerts_and_messages": alerts, "team": people, "staff": staff, "contacts": contacts, "memories": memories}


def _panel_down() -> bool:
    from .taskpanel import sync as tp_sync  # noqa: PLC0415 — sync builds on this module's neighbours
    return tp_sync.panel_down()


def _note_panel_failure() -> None:
    from django.utils import timezone as tz  # noqa: PLC0415
    from .taskpanel import sync as tp_sync  # noqa: PLC0415
    tp_sync._last_directory_sync["failed_at"] = tz.now()  # noqa: SLF001 — one record of the panel's health


def _panel_task(t: dict) -> dict:
    """One panel task as the model reads it: what, state, when due, when given, by whom."""
    return {"id": t.get("legacy_id") or t.get("uuid"), "title": t.get("title"), "status": t.get("status"), "priority": t.get("priority"),
            "due": t.get("due_at") or "", "given": str(t.get("created_at") or "")[:10], "from": t.get("sender_name") or t.get("sender_key") or ""}


def _person_panel_tasks(f: _Facts, name: str) -> dict:
    """One staff member's tasks as the panel holds them: the panel's person_tasks report wants the person, not words
    (his test, 28 Nov 2026: "Ankur Sir" in words only brought back the panel asking for a name)."""
    first = (name.split() or [""])[0]
    if not first:
        return {"error": "person_tasks needs the person's name in words"}
    people = list(StaffMember.objects.filter(active=True, name__icontains=first)[:5])
    if not people:
        return {"error": f"no staff member called {name}"}
    exact = [p for p in people if p.name.casefold() == name.casefold()]
    if len(people) > 1 and not exact:
        return {"ask": "which one", "people": [p.name for p in people]}
    s = exact[0] if exact else people[0]
    client = tp_client()
    if not hasattr(client, "person_tasks"):
        return {"error": "the company panel is not connected on this server"}
    try:
        rows = [_panel_task(t) for t in client.person_tasks(s.external_id, status="all")]
    except Exception as exc:  # noqa: BLE001 — the panel is another server; its failure is a fact for the model
        return {"error": f"the panel could not be read: {type(exc).__name__}"}
    open_rows = [r for r in rows if r["status"] != "done"]
    f.person_named = s.name
    return {"person": s.name, "department": s.department, "open": len(open_rows), "done": len(rows) - len(open_rows), "tasks": open_rows[:25]}


def _panel(f: _Facts, a: dict) -> dict:
    if not f.user.is_md:
        return {"error": "the company panel is only for the MD"}
    if str(a.get("report") or "") == "person_tasks":
        return _person_panel_tasks(f, " ".join(str(a.get("words") or "").split()))
    filters = {k: str(v) for k, v in (a.get("filters") or {}).items() if v} if isinstance(a.get("filters"), dict) else {}
    if a.get("count_only") or filters:
        # The panel counts under its own filters (result_mode=count): the exact total, no rows, no guessing.
        return datacards.panel_count(f.user, str(a.get("report") or ""), filters, {k: a.get(k) for k in ("from", "to") if a.get(k)})
    params: dict = {"group": str(a.get("report") or "")}
    if a.get("words"):
        params["words"] = str(a["words"])
    for k in ("from", "to"):
        if a.get(k):
            params[k] = str(a[k])
    try:
        view = datacards.build(f.user, "panel", f.include_private, params=params) or {}
    except Exception as exc:  # noqa: BLE001 — the panel is another server; its failure is a fact for the model
        return {"error": f"the panel could not be read: {type(exc).__name__}"}
    if view.get("ask"):
        return {"error": view["ask"]}
    rows = view.get("rows") or []
    return {"title": view.get("title") or "", "subtitle": view.get("subtitle") or "", "count": len(rows),
            "rows": rows[:25], "stats": view.get("stats") or [], "jarvis_summary": view.get("summary") or ""}


def _counts(f: _Facts, a: dict) -> dict:
    out = {"pending": dict(services.pending_split(f.user, f.dash, f.include_private)["counts"])}
    closed = (Status.COMPLETED, Status.CANCELLED)
    out["given_to_others_open"] = len([t for t in f.dash.get("given_tasks", []) if t["status"] not in closed])
    if f.user.is_md:
        out["with_staff_open"] = len([t for t in f.dash.get("delegated", []) if t["status"] not in closed])
        load: dict[str, int] = {}
        for t in services.team_work_qs().exclude(status__in=closed):  # everyone's open work, whoever gave it
            if t.assignee_user_id:
                load[t.assignee_user.spoken_name] = load.get(t.assignee_user.spoken_name, 0) + 1
        out["team_open_work"] = load
    return out


def _staff(f: _Facts, a: dict) -> dict:
    """The staff exactly as the staff card shows them (listviews.people_view: the panel's directory plus the team members
    with JARVIS accounts, the MD's own entry left out, the same department names), so what is said and what is on
    the screen never disagree (his test, 28 Nov 2026: the card said 8 teams, the voice said 7)."""
    from . import listviews  # noqa: PLC0415 — listviews builds on datacards, which builds on this module

    dept, missed = _department_asked(a)
    if missed:
        return missed
    rows = listviews.people_view(f.user, {"group": dept, "filter": "", "who": ""}).get("rows") or []
    by_dept: dict[str, int] = {}
    for r in rows:
        by_dept[r["who"]] = by_dept.get(r["who"], 0) + 1
    people = [{"name": r["title"], "department": r["who"], "level": r["kind"], "on_leave": bool(r.get("on_leave")),
               "leave": r.get("status") or "", "open_tasks": r.get("assigned", 0), "late": r.get("late", 0)} for r in rows[:60]]
    return {"count": len(rows), "by_department": by_dept, "people": people,
            "note": "the staff card's own list: the panel's directory plus the team members with JARVIS accounts" if not dept else ""}


def _department_asked(a: dict) -> tuple[str, dict | None]:
    """The department a lookup asked for, as the staff card names it; with a word that names no department, the answer
    the brain gets instead (no people, the real department names) — never the whole staff under another name."""
    from . import listviews  # noqa: PLC0415

    said = " ".join(str(a.get("department") or "").split())
    if not said:
        return "", None
    named = listviews.department_named(said)
    if named:
        return named, None
    known = sorted(set(listviews._departments().values()))  # noqa: SLF001
    return "", {"count": 0, "people": [], "note": f"no department called '{said}'; the departments are: {', '.join(known) or 'none'}"}


def _team(f: _Facts, a: dict) -> dict:
    """How the team is doing (11 Dec 2026, his "team progress" / "kaun peeche hai"): for each person on the staff card,
    their open and late work and what they finished today and in the last seven days. The same people and the same
    open counts as the staff card; the finished counts from the same work lists (what the speaker may see)."""
    from . import listviews  # noqa: PLC0415 — listviews builds on datacards, which builds on this module
    from .models import SharedTask, TaskPanelLink  # noqa: PLC0415

    dept, missed = _department_asked(a)
    if missed:
        return missed
    rows = listviews.people_view(f.user, {"group": dept, "filter": "", "who": ""}).get("rows") or []
    start_today = datetime.combine(f.today, datetime.min.time(), tzinfo=tu.IST)
    start_week = start_today - timedelta(days=6)
    mine_only = not (f.user.is_md or f.user.sees_md_diary)

    def finished(qs):
        qs = qs.filter(status=Status.COMPLETED, completed_at__gte=start_week)
        if mine_only:
            qs = qs.filter(created_by=f.user)
        stamps = [tu.to_local(c) for c in qs.values_list("completed_at", flat=True) if c]
        return sum(1 for s in stamps if s >= start_today), len(stamps)

    by_staff_today: dict[str, int] = {}
    by_staff_week: dict[str, int] = {}
    done = services.delegated_qs().filter(status=Status.COMPLETED, completed_at__gte=start_week)
    for staff_id, completed_at, created_by_id in done.values_list("staff_id", "completed_at", "created_by_id"):
        if not staff_id or not completed_at or (mine_only and created_by_id != f.user.id):
            continue
        key = str(staff_id)
        by_staff_week[key] = by_staff_week.get(key, 0) + 1
        if tu.to_local(completed_at) >= start_today:
            by_staff_today[key] = by_staff_today.get(key, 0) + 1
    links = dict(TaskPanelLink.objects.filter(active=True).values_list("actor_key", "user__role"))
    staff_by_id = {str(s.id): s for s in services.staff_qs()}
    pa_entry = next((s for s in staff_by_id.values() if links.get(s.external_id) == User.Role.PA), None)
    accounts = services.team()
    people = []
    for r in rows:
        rid = str(r.get("id") or "")
        if rid.startswith("user-"):
            mate = User.objects.filter(pk=int(rid[5:])).first()
            today_n, week_n = finished(services.person_tasks_qs(mate)) if mate else (0, 0)
        elif pa_entry is not None and rid == str(pa_entry.id):
            today_n, week_n = finished(services.pa_tasks_qs().exclude(origin=SharedTask.Origin.MD_MEET_PA))
        else:
            today_n, week_n = by_staff_today.get(rid, 0), by_staff_week.get(rid, 0)
            # The same person with a JARVIS account (listed once, as staff): her JARVIS work counts too, as on the card.
            entry = staff_by_id.get(rid)
            mate = listviews.staff_mate(entry, f.user, accounts) if entry is not None else None
            if mate is not None:
                more_today, more_week = finished(services.person_tasks_qs(mate))
                today_n, week_n = today_n + more_today, week_n + more_week
        people.append({"name": r["title"], "department": r["who"], "on_leave": bool(r.get("on_leave")),
                       "open": int(r.get("assigned") or 0), "late": int(r.get("late") or 0),
                       "done_today": today_n, "done_last_7_days": week_n})
    people.sort(key=lambda p: (-p["late"], -p["open"], p["name"]))
    return {"count": len(people), "people": people[:60],
            "totals": {k: sum(p[k] for p in people) for k in ("open", "late", "done_today", "done_last_7_days")},
            "note": "sorted with the most late work first" + ("; only the work the speaker gave" if mine_only else "")}


def _past_talks(f: _Facts, a: dict) -> dict:
    """The speaker's own diary of conversations (core/memory.py): never anyone else's."""
    def day(key):
        try:
            return date.fromisoformat(str(a.get(key) or "")[:10])
        except ValueError:
            return None

    found = memory.find_talks(f.user, str(a.get("words") or ""), day("date_from"), day("date_to"))
    return {"count": len(found), "talks": found,
            "note": "" if found else "no conversation in the diary matches; the diary starts on 11 Dec 2026"}


_LOOKUPS = {"diary": lambda f, a: diary_for_brain(f, a), "next_up": _next_up, "person": _person, "waiting": _waiting, "item": _item,
            "search": _search, "panel": _panel, "counts": _counts, "staff": _staff, "team": _team, "past_talks": _past_talks}


def diary_for_brain(f: _Facts, a: dict) -> dict:
    """The diary as the brain reads it: the first day also carries the one or two suggestion lines JARVIS adds after a
    day's list (core/suggest.py: free time and what fits in it; today, the one thing that needs him), so a schedule
    asked in any words gets the same help as "aaj ka schedule" (11 Dec 2026, his ask)."""
    out = _diary(f, a)
    days = out.get("days") or []
    if days:
        try:
            from . import suggest  # noqa: PLC0415 — suggest reads what this module gives

            # Ending in the one question a yes carries out (12 Dec 2026): the brain says it as given, and the server keeps
            # it as the open question when it did (core/suggest.py after()).
            tip = suggest.for_day(f, date.fromisoformat(days[0]["day"]), days[0], offers=True)
            if tip:
                days[0]["suggestion_en"], days[0]["suggestion_hi"] = tip.en, tip.hi
                suggest.hand(tip)
        except Exception:  # noqa: BLE001 — the diary stands without it
            log.exception("diary suggestion failed")
    return out


def run_lookup(f: _Facts, name: str, args: dict) -> dict:
    fn = _LOOKUPS.get(name)
    if fn is None:
        return {"error": f"no lookup named {name}"}
    try:
        return fn(f, args if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 — one failed lookup must not end the answer; the model is told
        log.exception("lookup %s failed", name)
        return {"error": f"{name} failed on the server"}


# ------------------------------------------------------------------ the model
_JSON = re.compile(r"\{.*\}", re.DOTALL)


def _parse(raw: str) -> dict | None:
    """The answer object from the model's final text (the whole text, else the first {...} in it)."""
    text = (raw or "").strip()
    candidates = [text]
    found = _JSON.search(text)
    if found:
        candidates.append(found.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and (str(data.get("say_en") or "").strip() or data.get("do") is True):
            return data
    return None


def wants_list(text: str) -> bool:
    return bool(LIST_WORDS.search(text or ""))


def try_answer(user, text: str, ctx: dict, include_private: bool, on_screen: dict | None,
               address: str, address_hi: str) -> dict | None:
    """One exact answer to the question, or None (the AI is off or could not be reached: the templates answer).
    Returns {"en", "hi", "about": [{"id", "title", "scope"}], "person": name, "view": card | None}."""
    if not settings.JARVIS_AI_ASK_ENABLED or not ai_brain.ai_available() or wants_list(text):
        return None
    if brains.local():
        # The local brain (8 Dec 2026): the act path answers questions itself; this second prompt would push the act
        # prompt out of the slow model's cache and cost the next sentence a full read.
        return None
    f = _Facts(user, include_private)
    context = {
        "now_india": f.now.isoformat(), "weekday": f.now.strftime("%A"),
        "speaker": {"name": user.spoken_name, "role": user.role, "address": address},
        "team": [{"name": u.spoken_name, "title": u.title_label} for u in services.team() if u.id != user.id],
        "conversation": ctx.get("conversation") or [],
        "last_list": ctx.get("last_list") or {},
        "on_screen": [{"id": i.get("id"), "title": i.get("title")} for i in ((on_screen or {}).get("items") or [])[:15]],
        "phone_unlocked": include_private,
    }
    system = [{"type": "text", "text": ASK_SYSTEM_PROMPT.format(reader=services.role_label(user), address=address, address_hi=address_hi),
               "cache_control": {"type": "ephemeral"}}]
    known = memory.context(user, address)  # what JARVIS knows about this person for good, and the week's talks (core/memory.py)
    if known:
        system.append({"type": "text", "text": known, "cache_control": {"type": "ephemeral"}})
    messages = [{"role": "user", "content": f"<context>\n{json.dumps(context, ensure_ascii=False, default=str)}\n</context>\n<question>\n{text[:1000]}\n</question>"}]
    client = ai_brain._get_answer_client()  # noqa: SLF001 — the long-timeout client, shared with web answers
    try:
        for _round in range(MAX_ROUNDS):
            response = client.messages.create(
                model=settings.JARVIS_AI_ASK_MODEL,
                max_tokens=2500,
                system=system,
                messages=messages,
                tools=TOOLS,
                output_config={"effort": settings.JARVIS_AI_ASK_EFFORT},
            )
            ai_usage.record(user, AiUsage.Kind.ANSWER, response)
            if response.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for block in response.content:
                    if getattr(block, "type", "") != "tool_use":
                        continue
                    facts = run_lookup(f, block.name, block.input or {})
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": json.dumps(facts, ensure_ascii=False, default=str)[:TOOL_RESULT_CHARS]})
                messages.append({"role": "user", "content": results})
                continue
            if response.stop_reason == "refusal":
                return None
            data = _parse(ai_brain._first_text(response))  # noqa: SLF001
            if data is None:
                log.warning("ask: the model's final text was not the answer object")
                return None
            if data.get("do") is True:
                # An instruction filed as a question ("QTC Developer 2 ko bolo…" sent as show): not answered, done.
                return {"do": True}
            return _finish(f, data)
        log.warning("ask: more than %s rounds of lookups; the templates answer", MAX_ROUNDS)
    except anthropic.RateLimitError:
        log.warning("ask: rate limited; the templates answer")
    except anthropic.APIStatusError as exc:
        log.warning("ask: API error %s; the templates answer. %s", exc.status_code, str(getattr(exc, "message", ""))[:200])
    except anthropic.APIConnectionError:
        log.warning("ask: AI unreachable; the templates answer")
    return None


def _finish(f: _Facts, data: dict) -> dict:
    about = []
    for raw in data.get("about") or []:
        i = f.known.get(str(raw))
        if i:
            about.append({"id": str(i["id"]), "title": i["title"], "scope": i.get("scope") or "shared"})
    view = None
    show = str(data.get("show") or "").strip()
    if show in datacards.VIEW_KINDS:
        params = data.get("show_params") if isinstance(data.get("show_params"), dict) else {}
        try:
            view = datacards.build(f.user, show, f.include_private, params=params)
        except Exception:  # noqa: BLE001 — the card is extra; the sentence is the answer
            log.exception("ask: the card %s could not be built", show)
            view = None
        if isinstance(view, dict) and view.get("ask"):
            view = None
    en = " ".join(str(data.get("say_en") or "").split())[:600]
    hi = " ".join(str(data.get("say_hi") or "").split())[:600]
    return {"en": en, "hi": hi if ai_brain._DEVANAGARI.search(hi) else "", "about": about, "person": f.person_named, "view": view}  # noqa: SLF001
