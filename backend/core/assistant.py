"""Turns one instruction into a draft: what JARVIS will do, and (when anything is unclear) the one question to ask.

When the instruction is complete and clear (who, what and, where it matters, when), JARVIS does it at once through
actions.py and says what it did, with an undo for a minute; otherwise the draft goes back to the phone as a card the
user confirms, and the phone (or the background voice) then saves it through the normal permission-checked paths.
"""
import difflib
import re
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

from . import ai_brain, ask, datacards, hinglish_parser, recurrence, scheduling, services
from . import lang as lang_mod
from . import timeutils as tu
from .models import CLOSED_STATUSES, Alert, Kind, Priority, PrivateTask, SharedTask, Status, User
from .taskpanel.client import TaskPanelError, get_client as tp_client
from .taskpanel.contracts import ALL_STAFF_WORDS, build_validate_body

TASK_ACTIONS = {"private_task", "md_request", "delegation", "team_delegation", "person_task", "person_meeting", "own_task",
                # the names cards had before the team (a card saved then, or an older phone, may still carry them)
                "pa_task", "pa_meeting", "pa_self_task", "mg_task"}
# Everything a card can save (a message is not a task, but it rides on the same card and the same yes).
SAVE_ACTIONS = TASK_ACTIONS | {"message"}
# What JARVIS saves by itself when the instruction was complete and clear (see _auto_save).
AUTO_ACTIONS = {"private_task", "own_task", "person_task", "person_meeting", "md_request", "message", "arrange_request"}
EDIT_ACTIONS = {"change_task", "delete_task"}
_CHANGE_FIELDS = {"title", "due_date", "due_time", "priority", "kind", "duration_minutes"}
# Drafts that put something in somebody's diary, and whose diary it is: the speaker's own, the person's they give it to,
# or the MD's (someone putting work in Sir's diary: they only ever hear "busy", never why).
_SLOT_ACTIONS = {"private_task": "self", "person_meeting": "self", "person_task": "person", "md_request": "md",
                 "change_task": "self", "arrange_request": "self", "own_task": "self",
                 "pa_meeting": "self", "pa_task": "person", "pa_self_task": "self"}
# "Abhi" / "now" / "turant": on a task or a message it means do it right away (no clock time, never "already passed");
# on a move ("Sharmaji wali meeting abhi kar do") it means this very moment.
_NOW_WORDS = re.compile(r"\b(abhi|abhi ke abhi|isi waqt|isi samay|right now|right away|now|turant|immediately|at once|straight away)\b"
                        r"|अभी|तुरंत|इसी वक़्त|इसी वक्त|इसी समय", re.IGNORECASE)
NOW_WINDOW = timedelta(minutes=30)  # a clock time this close to now, said with "abhi", is "now", not a deadline
MAX_SCHEDULE_QUESTIONS = 2  # ask about a clash at most twice, then take his word

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_KINDS = {k for k, _ in Kind.choices}
_PRIORITIES = {p for p, _ in Priority.choices}


def _safe_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat() if value else ""
    except ValueError:
        return ""


def _safe_time(value: str) -> str:
    return value if value and _HHMM.match(value) else ""


def _due_label(due_date: str, due_time: str) -> str:
    if not due_date:
        return ""
    d = date.fromisoformat(due_date)
    if due_time:
        return tu.due_phrase("TIMED", d, tu.combine_local(d, time.fromisoformat(due_time)))
    return tu.fmt_day(d)


def _due_label_hi(due_date: str, due_time: str) -> str:
    if not due_date:
        return ""
    d = date.fromisoformat(due_date)
    if due_time:
        return tu.due_phrase_hi("TIMED", d, tu.combine_local(d, time.fromisoformat(due_time)))
    return tu.fmt_day_hi(d)


_PRIORITY_HI = {"URGENT": "अर्जेंट", "HIGH": "हाई", "NORMAL": "नॉर्मल", "LOW": "लो"}
_KIND_HI = {"TASK": "टास्क", "MEETING": "मीटिंग", "CALL": "कॉल", "PAYMENT": "पेमेंट", "FOLLOW_UP": "फ़ॉलो-अप"}


def _say(draft: dict, en: str, hi: str = "") -> None:
    """A reply the server wrote, with its Hindi twin: the twin is what the voice says when the speaker's language
    is Hindi (see lang.py), the English line is what the screen shows and the English voice says."""
    draft["spoken_reply"], draft["reply_en"], draft["reply_hi"] = en, en, hi


def _ask(draft: dict, en: str, hi: str = "") -> None:
    """A question the server itself needs answered, with its Hindi twin."""
    draft["needs_clarification"], draft["question"], draft["question_hi"] = True, en, hi


# Words of the instruction itself, never of a title: "Sharma ji wali ko 7 baje kar do" names Sharma ji, not every item
# with "kar" or "wali" in it (that read-out list of candidates was his complaint, 25 Nov 2026).
_FILLER = {
    "wali", "wala", "waali", "waala", "wale", "baje", "bje", "baj", "kar", "karo", "kardo", "karna", "kare", "karna", "kardena",
    "hai", "hain", "tha", "thi", "abhi", "aaj", "kal", "parso", "subah", "shaam", "dopahar", "raat", "meeting", "meetings", "call",
    "task", "tasks", "kaam", "wala", "usko", "isko", "uski", "iski", "uska", "iska", "unko", "inko", "time", "badal", "badlo", "badlna",
    "change", "move", "shift", "hata", "hatao", "hatado", "delete", "cancel", "rakho", "rakh", "rakhdo", "dena", "dedo", "bhej", "bhejo",
    "bolo", "bata", "batao", "sir", "the", "with", "for", "and", "aur", "phir", "fir", "please", "jo", "woh", "wo", "yeh", "ye", "tak",
    "baad", "pehle", "minute", "minutes", "min", "ghante", "ghanta", "hour", "hours", "subah", "update", "urgent", "priority", "title",
    "name", "naam", "aage", "peeche", "age", "shift", "adjust", "kahin", "kahi", "koi", "baat", "nahi", "haan", "theek", "thik", "okay",
    "that", "this", "one", "set", "put", "make", "into", "from", "about", "mera", "meri", "mere", "apna", "apni", "kisi", "sath", "saath",
}


def _match_items(words: str, items: list[dict]) -> list[dict]:
    tokens = [t for t in re.findall(r"\w+", words.lower()) if len(t) > 2 and not t.isdigit() and t not in _FILLER]
    if not tokens:
        return []
    scored = []
    for item in items:
        title = item["title"].lower()
        score = sum(1 for t in tokens if t in title)
        if score:
            scored.append((score, item))
    if not scored:
        return []
    best = max(s for s, _ in scored)
    return [i for s, i in scored if s == best]


def _changes_from(cmd: dict, text: str = "") -> dict:
    """The validated new values for change_task (only the fields the model listed). "Abhi kar do" with no other
    change (and a span of a minute or two) means this very moment."""
    out = {}
    for field in cmd.get("changed_fields") or []:
        if field not in _CHANGE_FIELDS:
            continue
        value = cmd.get(field)
        if field == "title" and (value or "").strip():
            out["title"] = value.strip()[:200]
        elif field == "due_date" and _safe_date(value or ""):
            out["due_date"] = _safe_date(value)
        elif field == "due_time" and _safe_time(value or ""):
            out["due_time"] = value
        elif field == "priority" and value in _PRIORITIES:
            out["priority"] = value
        elif field == "kind" and value in _KINDS:
            out["kind"] = value
        elif field == "duration_minutes":
            try:
                mins = int(value or 0)
            except (TypeError, ValueError):
                mins = 0
            if 5 <= mins <= 1440:
                out["duration_minutes"] = mins
    # "5 minute baad kar do" / "in the next 5 minutes": the new moment, counted from now.
    try:
        span = max(0, min(int(cmd.get("due_in_minutes") or 0), 7 * 24 * 60))
    except (TypeError, ValueError):
        span = 0
    said_now = bool(_NOW_WORDS.search(text or ""))
    if span and cmd.get("intent") == "change_task":
        when = tu.now_local() + timedelta(minutes=0 if said_now and span <= 2 else span)
        out["due_date"], out["due_time"] = when.date().isoformat(), when.strftime("%H:%M")
    elif said_now and cmd.get("intent") == "change_task" and not ({"due_date", "due_time", "title", "priority"} & out.keys()):
        # "Sharmaji wali meeting abhi kar do": the model named no new time, the words did.
        when = tu.now_local()
        out["due_date"], out["due_time"] = when.date().isoformat(), when.strftime("%H:%M")
    return out


def describe_changes(changes: dict) -> str:
    bits = []
    if "title" in changes:
        bits.append(f"rename to '{changes['title']}'")
    if "due_date" in changes or "due_time" in changes:
        d = changes.get("due_date")
        t = changes.get("due_time")
        when = _due_label(d, t) if d else (tu.fmt_time(tu.combine_local(tu.today_local(), time.fromisoformat(t))) if t else "")
        bits.append(f"move to {when}" if d else f"time to {when}")
    if "priority" in changes:
        bits.append(f"priority to {changes['priority'].lower()}")
    if "kind" in changes:
        bits.append(f"type to {changes['kind'].lower().replace('_', '-')}")
    if "duration_minutes" in changes:
        bits.append(f"length to {tu.minutes_phrase(int(changes['duration_minutes']))}")
    return ", ".join(bits)


def describe_changes_hi(changes: dict) -> str:
    """The Hindi twin of describe_changes, as a question stem: "कल 4 बजे पर ले जाऊँ", "प्रायोरिटी हाई कर दूँ"."""
    bits = []
    if "title" in changes:
        bits.append(f"नाम '{changes['title']}' कर दूँ")
    if "due_date" in changes or "due_time" in changes:
        d = changes.get("due_date")
        t = changes.get("due_time")
        when = _due_label_hi(d, t) if d else (tu.fmt_time_hi(tu.combine_local(tu.today_local(), time.fromisoformat(t))) if t else "")
        bits.append(f"{when} पर ले जाऊँ" if d else f"समय {when} कर दूँ")
    if "priority" in changes:
        bits.append(f"प्रायोरिटी {_PRIORITY_HI.get(changes['priority'], changes['priority'].lower())} कर दूँ")
    if "kind" in changes:
        bits.append(f"टाइप {_KIND_HI.get(changes['kind'], changes['kind'].lower())} कर दूँ")
    if "duration_minutes" in changes:
        bits.append(f"{tu.minutes_phrase_hi(int(changes['duration_minutes']))} की कर दूँ")
    return ", ".join(bits)


def _chosen(cmd: dict, by_id: dict) -> list[dict]:
    """The items the model picked (target_refs, or the single target_ref), kept only if they really exist."""
    refs = [r for r in (cmd.get("target_refs") or []) if isinstance(r, str)]
    if not refs and cmd.get("target_ref"):
        refs = [cmd["target_ref"]]
    seen, out = set(), []
    for r in refs:
        if r in by_id and r not in seen:
            seen.add(r)
            out.append(by_id[r])
    return out


def _full_items(user: User, dash: dict | None = None) -> dict:
    """Every open item this person can act on, by id (the model's context carries only the first few of each list;
    an item pointed at on screen, or further ahead, is found here). `dash`: the lists already built for this turn."""
    dash = dash if dash is not None else services.dashboard(user)
    out = {}
    for key in ("overdue", "today", "upcoming", "anytime", "delegated", "given_tasks", "team_tasks", "pa_tasks", "mg_tasks", "md_tasks"):
        for item in dash.get(key) or []:
            if item.get("status") not in (Status.COMPLETED, Status.CANCELLED):
                out.setdefault(item["id"], item)
    return out


# A place in the list ("the second one", "doosra wala", "दूसरा task", "aakhri wala"): Roman words whole, Devanagari as
# written (no word boundary: matras are not word characters). -1 = the last one.
_ORDINAL_WORDS = {
    0: ("first", "1st", "pehla", "pehli", "pahla", "pahli", "pehle wala", "pehle wali", "pehle waala", "pehle waali",
        "पहला", "पहली", "पहले वाला", "पहले वाली"),
    1: ("second", "2nd", "doosra", "doosri", "dusra", "dusri", "doosre wala", "dusre wala", "doosre wali", "dusre wali",
        "दूसरा", "दूसरी", "दूसरे वाला", "दूसरे वाली"),
    2: ("third", "3rd", "teesra", "teesri", "tisra", "tisri", "teesre wala", "tisre wala", "तीसरा", "तीसरी", "तीसरे वाला"),
    3: ("fourth", "4th", "chautha", "chauthi", "chauthe wala", "चौथा", "चौथी", "चौथे वाला"),
    4: ("fifth", "5th", "paanchva", "paanchvi", "paanchwa", "paanchwi", "panchva", "panchvi", "panchwa",
        "पाँचवाँ", "पाँचवा", "पांचवा", "पांचवां", "पाँचवीं", "पांचवीं", "पांचवी"),
    -1: ("last one", "last wala", "last wali", "last item", "last task", "last meeting", "aakhri", "akhri", "aakhiri", "antim",
         "आख़िरी", "आखिरी", "अंतिम"),
}
_ORDINAL_ROMAN = {idx: re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words if w.isascii()) + r")(?!\w)", re.IGNORECASE)
                  for idx, words in _ORDINAL_WORDS.items()}
_ORDINAL_HINDI = {idx: tuple(w for w in words if not w.isascii()) for idx, words in _ORDINAL_WORDS.items()}
_ORDINAL_NUMBER = re.compile(r"\b(?:number|no\.?|item|option|नंबर)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:number|nambar|नंबर)", re.IGNORECASE)
# "it", "that one", "isko": the sentence points at something rather than naming it.
_POINTING = re.compile(r"\b(it|this|that|these|those|ye|yeh|isko|iska|iski|ise|is|usko|uska|uski|use|us|wo|woh|wahi|yahi)\b"
                       r"|इसको|इसे|इसका|इसकी|उसको|उसे|उसका|उसकी|ये|यह|वो|वह", re.IGNORECASE)
# A question of its own ("kitni meetings hain?", "kya aaya?", "kab hai?"), not an answer to "which one?".
_FRESH_QUESTION = re.compile(r"\b(kitn[aeio]|kaun ?s[aie]|kya|kab|kahan|kidhar|how many|how much|what|when|where|which|who|is there|"
                             r"koi|batao|dikhao)\b|कितन[ाेी]|क्या|कब|कहाँ|कौन|बताओ|दिखाओ|\?\s*$", re.IGNORECASE)
# "she", "uska", "unko": the person spoken about a moment ago (last_list.about), not named again.
_PRONOUN = re.compile(r"\b(she|he|her|his|him|usko|uska|uski|uske|unko|unka|unki|unke|unhe|unhein|unhen)\b"
                      r"|उसको|उसका|उसकी|उसके|उनको|उनका|उनकी|उनके|उन्हें", re.IGNORECASE)


def _ordinal_index(text: str) -> int | None:
    """The place named in the sentence as a list index (0 = first, -1 = last), or None when none or more than one."""
    low = text.lower()
    found = set()
    for idx, pattern in _ORDINAL_ROMAN.items():
        if pattern.search(low):
            found.add(idx)
    for idx, words in _ORDINAL_HINDI.items():
        if any(w in text for w in words):
            found.add(idx)
    m = _ORDINAL_NUMBER.search(low)
    if m:
        n = int(m.group(1) or m.group(2))
        if n >= 1:
            found.add(n - 1)
    return found.pop() if len(found) == 1 else None


def _last_items(ctx: dict) -> list[dict]:
    """The items of the list JARVIS answered with a moment ago (services.last_view), for when the phone sent no card."""
    return [i for i in ((ctx.get("last_list") or {}).get("items") or []) if isinstance(i, dict) and i.get("id")]


def _pointed(user: User, on_screen: dict | None, full_text: str, chosen: list[dict], last_items: list | None = None) -> list[dict]:
    """What "it" / "ye" / "dono" / "the second one" means: the items of the card on screen, else (no card: the live
    voice line, the background listener) the items of the list JARVIS answered with a moment ago. "Doosra" / "the
    first one" = that place in the list AS IT WAS SHOWN (a place whose item has since closed points at nothing, so
    JARVIS asks instead of acting on the wrong one); "dono" / "sab" = all of them; words from a title = those; one
    item and nothing else named = that item (from the remembered list only when the sentence points, "isko", "it");
    else nothing. Every id goes through the items this person may act on right now (_full_items), so a remembered
    id never reaches a closed item or someone else's."""
    if chosen:
        return chosen
    on_card = isinstance(on_screen, dict) and bool(on_screen.get("items"))
    listed = [i for i in (on_screen["items"] if on_card else (last_items or [])) if isinstance(i, dict) and i.get("id")]
    if not listed:
        return chosen
    full = _full_items(user)
    idx = _ordinal_index(full_text)
    if idx is not None:
        pick = listed[idx] if -len(listed) <= idx < len(listed) else None
        return [full[pick["id"]]] if pick is not None and pick["id"] in full else []
    shown = [full[i["id"]] for i in listed if i["id"] in full]
    if not shown:
        return chosen
    if _ALL_OF_THEM.search(full_text):
        return shown
    by_words = _match_items(full_text, shown)
    if by_words:
        return by_words
    if len(shown) == 1 and (on_card or _POINTING.search(full_text)):
        return shown
    return []


def _pick_choice(text: str, items: list[dict], by_words: bool = True) -> list[dict]:
    """The answer to "which one?" read by the server: "doosra" / "the first one" by its place among the choices
    offered, or (by_words) the words of exactly one title ("Pune wala"); [] when the answer fits none or several."""
    idx = _ordinal_index(text)
    if idx is not None:
        return [items[idx]] if -len(items) <= idx < len(items) else []
    if by_words:
        hits = _match_items(text, items)
        return hits if len(hits) == 1 else []
    return []


# An item named by its clock time (25 Nov 2026): "saade das wali ko 11 baje kar do", "4 baje wali hata do", "uske
# baad wali ko 1 baje". The words before "wali" are read as a time, the item at that time is the one meant (today's
# first, else the soonest ahead), "uske baad wali" is the next one on that day, and "ko <time>" after it is its new time.
_TIME_TARGET = re.compile(r"(.{0,22}?)\s*(?:ki|ke|ko)?\s*(?:wali|wala|waali|waala|वाली|वाला)\b", re.IGNORECASE)
_NEXT_WALI = re.compile(r"\b(?:us|is|uss|iss)\s*ke\s+baad\s+wal[ai]\b|उसके बाद वाल[ाी]|इसके बाद वाल[ाी]", re.IGNORECASE)
_NEW_TIME = re.compile(r"\bko\b([^,;]{0,22})", re.IGNORECASE)
# "kahin aur" / "kahi aur" ("somewhere else") is not a join between two instructions.
_CLAUSE_SPLIT = re.compile(r"\s*(?:,|;|(?<!kahin )(?<!kahi )\baur\b|\band\b|\bphir\b|\bfir\b|और|फिर)\s*", re.IGNORECASE)


def _starts(item: dict):
    start = item.get("scheduled_start") or item.get("due_at")
    try:
        return tu.to_local(datetime.fromisoformat(start)) if start else None
    except (TypeError, ValueError):
        return None


def _time_targets(text: str, user: User) -> list[tuple[dict, str]]:
    """[(item, new HH:MM or ""), ...] in the order said, for every clause that names an item by its time."""
    full = _full_items(user)
    timed = [(s, it) for it in full.values() if (s := _starts(it)) is not None]
    low = hinglish_parser._hours_as_digits(text.lower())  # noqa: SLF001 — "saade das" -> "saade 10", as the parser reads it
    today = tu.today_local()
    day = None
    if re.search(r"\bparso\b|परसों", low):
        day = today + timedelta(days=2)
    elif re.search(r"\bkal\b|कल", low):
        day = today + timedelta(days=1)
    elif re.search(r"\baaj\b|आज", low):
        day = today
    out: list[tuple[dict, str]] = []
    prev = None
    for clause in _CLAUSE_SPLIT.split(low):
        m = _TIME_TARGET.search(clause)
        if not m:
            continue
        target = None
        if _NEXT_WALI.search(clause) and prev is not None:
            p_start = _starts(prev)
            after = sorted((s, it) for s, it in timed if p_start is not None and s.date() == p_start.date() and s > p_start and it["id"] != prev["id"])
            target = after[0][1] if after else None
        else:
            hhmm, _explicit = hinglish_parser._extract_time(m.group(1), None, [])  # noqa: SLF001 — the parser's own clock reading
            if hhmm:
                cands = sorted((s, it) for s, it in timed if s.strftime("%H:%M") == hhmm and (day is None or s.date() == day))
                if day is None and len(cands) > 1:
                    todays = [c for c in cands if c[0].date() == today]
                    ahead = [c for c in cands if c[0] >= tu.now_local()]
                    cands = todays or ahead or cands
                if cands:
                    target = cands[0][1]
        new = ""
        n = _NEW_TIME.search(clause[m.end():])
        if n:
            hh, _e = hinglish_parser._extract_time(n.group(1), None, [])  # noqa: SLF001
            new = hh or ""
        if target is not None:
            out.append((target, new))
            prev = target
    return out


_DAY_WORDS = {"aaj": 0, "आज": 0, "kal": 1, "कल": 1, "parso": 2, "परसों": 2}


def _pick_by_when(text: str, user: User, choices: list[dict]) -> list[dict]:
    """The answer to "which one?" given by WHEN it is: "kal wali", "4 baje wali", "saade das wali", "Friday wali"; the
    choices (id + title) that sit at that day or time, when exactly one does."""
    ids = {str(c.get("id")) for c in choices if isinstance(c, dict) and c.get("id")}
    by_time = [t for t, _n in _time_targets(text, user) if str(t.get("id")) in ids]
    if len(by_time) == 1:
        return [c for c in choices if str(c.get("id")) == str(by_time[0]["id"])]
    low = text.lower()
    today = tu.today_local()
    day = next((today + timedelta(days=n) for w, n in _DAY_WORDS.items() if re.search(rf"\b{w}\b", low)), None)
    if day is None:
        for n, name in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")):
            if name in low:
                day = today + timedelta(days=(n - today.weekday()) % 7)
                break
    if day is None:
        return []
    full = _full_items(user)
    on_day = []
    for c in choices:
        it = full.get(str(c.get("id")))
        if not it:
            continue
        start = _starts(it)
        when = start.date() if start else (date.fromisoformat(it["due_date"]) if it.get("due_date") else None)
        if when == day:
            on_day.append(c)
    return on_day if len(on_day) == 1 else []


def _change_now(user: User, draft: dict, item: dict, address: str, address_hi: str) -> None:
    """A clear change to one item ("Sharma ji wali ko 7 baje kar do", "isko urgent kar do", "iska naam X rakh do"):
    done at once, undo for a minute (his rule: specific = done). A day or time that lands on another meeting is not
    done blind: the diary is looked at first and the named clash question stands (see _settle_move_clash)."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    changes = dict(draft.get("changes") or {})
    draft["targets"], draft["target"] = [item], item
    if {"due_date", "due_time"} & changes.keys():
        _advise_schedule(user, draft, address)
        draft["_advised"] = True
        if (draft.get("schedule") or {}).get("question"):
            return  # the clash question stands: the card waits for his answer
    task = _target_task(item)
    if task is None:
        draft["action"] = "answer"
        _say(draft, f"{address}, I could not find that item any more.", f"{address_hi}, वो आइटम अब मिला नहीं।")
        return
    scope = item.get("scope") or ("private" if isinstance(task, PrivateTask) else "shared")
    local = tu.to_local(task.due_at) if task.due_at else None
    apply: dict = {}
    refs: list[dict] = []
    if {"due_date", "due_time"} & changes.keys():
        d = _safe_date(str(changes.get("due_date") or "")) or (local.date().isoformat() if local else
                                                               task.due_date.isoformat() if task.due_date else tu.today_local().isoformat())
        t = _safe_time(str(changes.get("due_time") or "")) or (local.strftime("%H:%M") if local else "")
        apply["due_date"] = date.fromisoformat(d)
        if t:
            apply["due_time"] = time.fromisoformat(t)
        refs.append({"type": "moved", "scope": scope, "id": str(task.id),
                     "before": {"due_date": task.due_date.isoformat() if task.due_date else "", "due_time": local.strftime("%H:%M") if local else ""}})
    before: dict = {}
    for key in ("title", "priority", "kind", "duration_minutes"):
        if key in changes and changes[key] not in (None, ""):
            apply[key] = changes[key]
            before[key] = (task.estimated_minutes or 0) if key == "duration_minutes" else getattr(task, key)
    if before:
        refs.append({"type": "edited", "scope": scope, "id": str(task.id), "before": before})
    try:
        if scope == "private":
            services.update_private_task(user, str(task.id), apply, task.version)
        else:
            _task, req = services.change_shared_task(user, str(task.id), apply, task.version, "")
            if req is not None:
                sir, sir_hi = services.md_address(), services.md_address_hi()
                draft["action"], draft["card_done"] = "answer", True
                _say(draft, f"{address}, that is {sir}'s own work: I've asked {sir}.", f"{address_hi}, ये {sir_hi} का अपना काम है: {sir_hi} से पूछ लिया है।")
                return
    except (services.ServiceError, ObjectDoesNotExist, ValueError) as exc:
        draft["action"] = "answer"
        _say(draft, f"{address}, I could not change {item['title']}: {getattr(exc, 'message', 'it has changed meanwhile')}.",
             f"{address_hi}, {item['title']} नहीं बदल पाया।")
        return
    actions.remember_done(user, refs, item["title"])
    draft["action"], draft["card_done"], draft["booked"], draft["undo"], draft["schedule"] = "answer", True, True, True, None
    _say(draft, f"Done: {item['title']}, {describe_changes(changes)}.", f"हो गया: {item['title']}, {describe_changes_hi(changes)}।")


def _moves_clear(user: User, pairs: list[tuple[dict, str]]) -> bool:
    """Do these moves land on nothing? (A meeting or call onto another meeting, call or fixed block is a clash: then
    the first is asked about the usual way instead of both being done blind.)"""
    prefs = services.get_prefs(user)
    exclude = [str(it["id"]) for it, _n in pairs]
    for it, hhmm in pairs:
        if it.get("kind") not in (Kind.MEETING, Kind.CALL):
            continue
        start = _starts(it)
        if start is None:
            continue
        review = scheduling.review(user, kind=it["kind"], due_date=start.date().isoformat(), due_time=hhmm,
                                   minutes=it.get("estimated_minutes"), prefs=prefs, exclude_ids=exclude)
        if any(c.get("routine") or c.get("kind") in (Kind.MEETING, Kind.CALL) for c in review.get("clashes") or []):
            return False
    return True


def _cancel_now(user: User, targets: list[dict]) -> tuple[list[dict], list[dict], int]:
    """Cancel these at once (a cancel, never an erase: "undo" brings them back). Returns (done, failed, requests):
    the items cancelled, the ones that could not be, and how many became a request for the MD instead."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    done, failed, requests, refs = [], [], 0, []
    for t in targets:
        try:
            if t.get("scope") == "private":
                services.update_private_task(user, t["id"], {"status": Status.CANCELLED}, t.get("version") or 1)
            else:
                staffed = SharedTask.objects.filter(id=t["id"], assignee_type=SharedTask.Assignee.STAFF).select_related("staff").first()
                if staffed is not None:
                    # Work in the staff panel: its gateway has no cancel (27 Nov 2026), so it cannot be taken back
                    # from here; said plainly, never pretended.
                    failed.append({**t, "why": "panel", "who": staffed.staff.name if staffed.staff_id else "the staff"})
                    continue
                _task, req = services.change_shared_task(user, t["id"], {"status": Status.CANCELLED}, t.get("version") or 1, "")
                if req is not None:
                    requests += 1
                    continue
            refs.append({"type": "cancelled", "scope": t.get("scope") or "shared", "id": t["id"], "before": t.get("status") or Status.OPEN})
            done.append(t)
        except (services.ServiceError, ObjectDoesNotExist, ValueError, KeyError):
            failed.append(t)
    if refs:
        actions.remember_done(user, refs, done[0]["title"] if done else "")
    return done, failed, requests


def _named(items: list[dict], limit: int = 3) -> str:
    """The items to choose from, each with its day, so twins ("Meeting with Aman" on two days) can be told apart:
    "Meeting with Aman (Thu 12 Nov at 11 AM, late); Meeting with Aman (Sat 12 Dec at 11 AM)"."""
    out = []
    for m in items[:limit]:
        label = m.get("due_label") or ""
        late = ", late" if m.get("overdue") else ""
        out.append(f"{m['title']} ({label}{late})" if label else m["title"])
    return "; ".join(out)


_PA_WORDS = {"pa", "p.a.", "p a", "meri pa", "my pa", "mera pa", "assistant", "my assistant", "personal assistant"}


def _is_pa_name(name: str) -> bool:
    norm = " ".join((name or "").lower().split())
    if not norm:
        return False
    if norm in _PA_WORDS:
        return True
    pa = services.get_pa()
    if not pa:
        return False
    names = {n.lower() for n in (pa.display_name, pa.first_name, pa.username, pa.get_full_name()) if n}
    return norm in names


_PERSONAL = re.compile(
    r"\b(mera|meri|mere|mujhe|mujhko|personal|yaad|remind me|reminder|my own|khud|apna|apni)\b", re.IGNORECASE)
_TASK_WORD = re.compile(r"\b(tasks?|to-?dos?)\b|टास्क|टास्क्स", re.IGNORECASE)
_MEETING_WORD = re.compile(r"\b(meetings?|calls?|appointments?|schedule|plan|agenda|baithak)\b|मीटिंग|मीटिंग्स|कॉल|बैठक|प्लान|शेड्यूल", re.IGNORECASE)
_OWN_WORD = re.compile(r"\b(apna|apne|apni|khud|own|personal|niji)\b|अपना|अपने|अपनी|खुद|पर्सनल|निजी", re.IGNORECASE)
# "Staff list dikhao", "meri team ke naam", "kaun kaun hai": the PEOPLE are asked for, not the work given to them.
_PEOPLE_LIST = re.compile(r"\b(staff|team|employees?|log|logon|members?)\b[^.?!]{0,30}\b(list|naam|names?|kaun kaun|kaun hai|kaun kaun hai|members?|directory)\b"
                          r"|\b(list|names?|directory) of (?:my |the |our )?(staff|team|employees|people)\b|\b(staff|team) (?:ki |ka )?list\b"
                          r"|स्टाफ़ (?:की |का )?लिस्ट|स्टाफ (?:की |का )?लिस्ट|टीम (?:की |का )?लिस्ट|कौन कौन", re.IGNORECASE)
# "Kitne task hain?": a count was asked for, so the answer is the number alone (the rest only when asked).
_COUNT_Q = re.compile(r"\b(kitne|kitni|kitna|how many|count)\b|कितने|कितनी|कितना", re.IGNORECASE)
_COUNT_VIEWS = {"tasks", "today", "pending", "upcoming", "late", "official", "private", "pa", "staff", "person", "done", "week",
                "nodate", "section", "department"}


def _first_clause(line: str, hindi: bool = False) -> str:
    """"Sir, today you have 20 tasks: 10 done, 10 open. First: X" -> "Sir, today you have 20 tasks." (the number was asked)."""
    if not line:
        return line
    head = re.split(r"[:;]", line, maxsplit=1)[0].rstrip(" .।")
    return head + ("।" if hindi else ".")


_WORK_WORDS = re.compile(r"\b(tasks?|kaam|work|diya|diye|di|pending|late|overdue|assign\w*|progress|performance|busy|free|load)\b|टास्क|काम|पेंडिंग", re.IGNORECASE)
# "Dono", "both", "sab", "all of them": the answer to "which one?" is every one offered.
_ALL_OF_THEM = re.compile(r"\b(dono|donon|dono ko|dono hi|both|both of them|sab|sabhi|sab ko|saare|sare|all|all of them|teeno|teenon|charo|charon)\b"
                          r"|दोनों|सब|सभी|सारे|तीनों|चारों", re.IGNORECASE)
# "Inme se kitne…", "of these…": a question about the list just answered, not a fresh one.
_AMONG_WORD = re.compile(r"\b(inme|inmein|in me|isme|ismein|unme|unmein|of these|of those|among (?:these|those|them)|out of (?:these|those)|from these)\b"
                         r"|इनमें|इसमें|उनमें", re.IGNORECASE)
_WITH = re.compile(r"\b(ke saath|ke sath|ke sang|with)\b", re.IGNORECASE)
_TEAM_SUFFIX = re.compile(r"\b(team|department|dept|waalon|walon|waale|wale|log)\s*$", re.IGNORECASE)


def _is_manager_name(name: str) -> bool:
    norm = " ".join((name or "").lower().split())
    if not norm:
        return False
    if norm in {"manager", "the manager", "manager sahab", "manager ji"}:
        return True
    mg = services.get_manager()
    if not mg:
        return False
    return norm in {n.lower() for n in (mg.display_name, mg.first_name, mg.get_full_name()) if n}


def _mentions_pa(text: str) -> bool:
    low = f" {text.lower()} "
    if any(f" {w} " in low for w in ("pa", "p.a.", "meri pa", "my pa", "assistant")):
        return True
    pa = services.get_pa()
    return bool(pa and any(n and f" {n.lower()} " in low for n in (pa.display_name, pa.first_name)))


_FOR_SIR = re.compile(r"\b(sir|md|boss|sahab|saab|ma'?am|mam|madam|maidam|mem)\b|सर|मैम|मैडम|मेम|साहब|बॉस", re.IGNORECASE)
# A team member speaking about themselves ("mera reminder", "I have to", "mujhe yaad dilana").
_PA_OWN = re.compile(
    r"\b(mera|meri|mere|mujhe|mujhko|maine|khud|apna|apni|apne|personal|my|mine|myself|for me|remind me|"
    r"i have to|i need to|i will|i'll|i must)\b|मेरा|मेरी|मेरे|मुझे|मुझको|मैंने|अपना|अपनी|अपने|खुद", re.IGNORECASE)
_GROUP_WORDS = re.compile(r"\b(everyone|everybody|sab|sabhi|sabko|whole team|poori team|puri team|all staff|team|"
                          r"department|dept|waalon|walon|waale|wale)\b", re.IGNORECASE)


def _last_cue(pattern: re.Pattern, text: str) -> int:
    """Where the pattern was last said (-1 if never): in "…. mere liye" the answer comes last and wins."""
    found = [m.start() for m in pattern.finditer(text)]
    return found[-1] if found else -1


_NAME_SPLIT = re.compile(r"\s*(?:,|&|/|;|\band\b|\baur\b|\bevam\b|\btatha\b|और)\s*", re.IGNORECASE)


def _recipients_of(cmd: dict) -> list[str]:
    """The names (or jobs, or groups) the work or message is FOR, as said: the model's list, else the name(s) in
    staff_name ("Sunil", or several: "Sunil, Mansi" / "Sunil aur Mansi")."""
    out = []
    raw = list(cmd.get("recipients") or [])
    if not raw:
        raw = [p for p in _NAME_SPLIT.split(str(cmd.get("staff_name") or "")) if p]
    for n in raw:
        n = " ".join(str(n or "").split())
        if n and n.lower() not in {x.lower() for x in out}:
            out.append(n)
    return out[:20]


def _team_in_text(user: User, text: str) -> list:
    """People on the team named in the words themselves: by name, or the PA by "PA" / "meri PA" / "assistant". Other
    jobs are not read from free words ("bank manager" is not the manager)."""
    low = f" {services.norm_person(text)} "
    found = []
    for u in services.team():
        if u.id == user.id or u.is_md:
            continue
        names = {services.norm_person(n) for n in (u.display_name, u.first_name, u.get_full_name()) if n}
        if any(n and f" {n} " in low for n in names) or (u.is_pa and _mentions_pa(text)):
            found.append(u)
    return found


def _team_person(user: User, name: str):
    """(person, status) for one name on the JARVIS team: known / close / ambiguous / unknown."""
    found = services.find_people(name)
    if found["status"] in ("known", "close"):
        return found["people"][0], found["status"]
    return None, found["status"]


def _route_intent(user: User, cmd: dict, text: str) -> str:
    """Final say on where a task goes. The AI proposes; these rules keep the routing safe and predictable.

    Returns one of: create_task (the MD's own), pa_own (a team member's own), assign_to_person (work for someone on
    the team), meet_with_person (a meeting between the speaker and a team member), request_for_md, assign_to_staff
    (TaskPanel staff), assign_to_team, needs_destination, send_alert, or the model's other intents unchanged."""
    intent = cmd.get("intent", "unknown")
    # The words cards and the offline parser used before the team.
    if intent in {"assign_to_pa", "assign_to_manager"}:
        if not _recipients_of(cmd):
            who = services.get_pa() if intent == "assign_to_pa" else services.get_manager()
            cmd["staff_name"] = who.spoken_name if who else ("PA" if intent == "assign_to_pa" else "manager")
        intent = "assign_to_person"
    elif intent == "meet_with_pa":
        # The model's "meeting with the PA" counts only when the PA is really named (in this item, or in the sentence
        # when it holds only this item): a meeting with someone else is never with the PA, whatever the model said.
        one = not (cmd.get("more_items") or cmd.get("_sub"))
        pa_here = _mentions_pa(cmd.get("title") or "") or any(_is_pa_name(str(p)) for p in (cmd.get("people") or [])) \
            or (one and _mentions_pa(text))
        if _recipients_of(cmd) and not pa_here:
            intent = "meet_with_person"
        elif pa_here:
            pa = services.get_pa()
            cmd["staff_name"], cmd["recipients"] = (pa.spoken_name if pa else "PA"), []
            intent = "meet_with_person"
        else:
            intent = "create_task"
    names = _recipients_of(cmd)
    staff_name = (cmd.get("staff_name") or "").strip()
    # A plain reminder ("2 minute baad yaad dilana") is the speaker's own: never "whose is it?".
    if cmd.get("kind") == "REMINDER" and intent in {"create_task", "needs_destination", "request_for_md"}:
        return "create_task" if user.is_md else "pa_own"
    # An approval with nobody named is asked of the MD (the usual case: "50 hazaar ka approval chahiye").
    if cmd.get("kind") == "APPROVAL" and intent in {"create_task", "needs_destination", "request_for_md"} and not names and not user.is_md:
        return "request_for_md"
    if intent == "send_alert":
        return intent
    # "All staff / Accounts team" said as a person's name -> work for a group.
    if intent in {"assign_to_staff", "assign_to_person"} and len(names) <= 1 and \
            (staff_name.lower() in ALL_STAFF_WORDS or _TEAM_SUFFIX.search(staff_name) or staff_name.lower() in services.EVERYONE_WORDS):
        if services.STAFF_GROUP.search(staff_name):
            cmd["team_name"] = "staff"      # "sab staff": the TaskPanel staff list
        elif staff_name.lower() in ALL_STAFF_WORDS | services.EVERYONE_WORDS:
            cmd["team_name"] = "all"        # "sab ko", "everyone": the team
        else:
            cmd["team_name"] = _TEAM_SUFFIX.sub("", staff_name).strip()
        return "assign_to_team"
    # A person named for the work: someone on the JARVIS team comes first, a TaskPanel staff member only when nobody
    # on the team has that name or job ("Sunil ko bolo" is Sunil's JARVIS list, never TaskPanel).
    if intent in {"assign_to_staff", "assign_to_person", "needs_destination"} and names:
        team_hits = [_team_person(user, n) for n in names]
        if all(p is not None for p, _ in team_hits):
            people = [p for p, _ in team_hits]
            if all(p.id == user.id for p in people):
                return "create_task" if user.is_md else "pa_own"   # "mujhe hi karna hai": their own
            if all(p.is_md for p in people) and not user.is_md:
                return "request_for_md"
            intent = "assign_to_person"
        elif intent == "assign_to_person" and len(names) == 1 and any(services.resolve_staff(names[0])):
            # Not on the team, but a TaskPanel staff member has that name (or one close to it: the staff path then
            # takes the one person it clearly is, or asks "did you mean…?", never "nobody called that on the team").
            intent = "assign_to_staff"
        elif intent == "assign_to_staff" and any(st in ("known", "close", "ambiguous") for _, st in team_hits):
            intent = "assign_to_person"
    # A meeting or call WITH someone on the team is the speaker's meeting with that person (they are told and both
    # are reminded); with the MD (from anyone else) it goes in his diary as work for him (md_request).
    if cmd.get("kind") in {Kind.MEETING, Kind.CALL} and intent in {"assign_to_person", "create_task", "needs_destination",
                                                                    "meet_with_person", "assign_to_staff"}:
        with_whom = [str(p) for p in (cmd.get("people") or [])] + (names if intent == "meet_with_person" else [])
        one_of_many = bool(cmd.get("more_items")) or bool(cmd.get("_sub"))
        said_with = bool(_WITH.search(cmd.get("title") or "")) or (not one_of_many and bool(_WITH.search(text)))
        mates = [p for p in (_team_person(user, n)[0] for n in with_whom) if p is not None and p.id != user.id]
        if not mates and said_with:
            # The words name the person even when the reading did not list them ("meri PA ke saath meeting").
            mates = _team_in_text(user, (cmd.get("title") or "") if one_of_many else text)
        if mates and (said_with or intent == "meet_with_person"):
            # Everyone named attends ("Nikki aur Mansi ke saath meeting"): one meeting, every diary looked at.
            cmd["staff_name"], cmd["recipients"] = mates[0].spoken_name, [m.spoken_name for m in mates]
            if mates[0].is_md and not user.is_md:
                intent = "request_for_md"
            else:
                return "meet_with_person"
        elif intent == "meet_with_person":
            intent = "create_task"  # a meeting with someone who is not on the team is the speaker's own meeting
    if intent == "meet_with_person" and not names:
        intent = "create_task"
    # Offline parser cannot judge ownership: unless it is plainly the MD's own, ask.
    if cmd.get("engine") == "rules" and intent == "create_task" and cmd.get("kind") == Kind.TASK \
            and not _PERSONAL.search(text):
        intent = "needs_destination"
    if user.is_assistant:
        # Whose is it? For Sir, their own, or someone else: it is never assumed to be Sir's. The model judges the
        # meaning ("Sir ki cab book karni hai" is THEIR job); the words must back it up.
        sir_at, own_at = _last_cue(_FOR_SIR, text), _last_cue(_PA_OWN, text)
        md_user = services.get_md()
        md_name = (md_user.first_name or "").strip().lower() if md_user else ""
        if md_name:
            sir_at = max(sir_at, f" {text.lower()} ".rfind(f" {md_name} "))
        for_sir, own = sir_at >= 0, own_at >= 0
        if intent == "needs_destination" and (own or for_sir):
            intent = "pa_own" if own_at > sir_at else "request_for_md"
        elif intent == "create_task" and cmd.get("engine") == "rules":
            intent = "needs_destination" if not (own or for_sir) else "pa_own" if own_at > sir_at else "request_for_md"
        elif intent == "create_task":       # the model says it is their own
            intent = "pa_own"
        elif intent == "request_for_md" and not for_sir and not any(_team_person(user, n)[0] is not None
                                                                     and _team_person(user, n)[0].is_md for n in names):
            intent = "pa_own" if own else "needs_destination"
        if intent == "needs_destination":
            # Not said to be for the MD or for someone on the team: it is their own, and JARVIS does not ask. The
            # read-back says so ("your own"), and "nahi, Sir ke liye" turns it into a request.
            intent = "pa_own"
        if intent in {"accept_request", "decline_request"}:
            intent = "unknown"
    elif intent == "request_for_md":
        intent = "create_task"
    return intent


def _prepare_team(draft: dict, cmd: dict, address: str, address_hi: str):
    members, skipped, label = services.team_members(cmd.get("team_name") or "all")
    draft["team"] = {
        "label": label,
        "members": [_staff_option(s) for s in members],
        "skipped": [_staff_option(s) for s in skipped],
    }
    draft["category_key"] = settings.TASKPANEL_DEFAULT_CATEGORY  # mixed departments: use the general category
    if draft["priority"] == Priority.LOW:
        draft["priority"] = Priority.NORMAL
    if not members:
        if not label:
            _ask(draft, f"{address}, I couldn't find anyone in that team. Which team or person should do this?",
                 f"{address_hi}, उस टीम में कोई नहीं मिला। ये किस टीम या किस व्यक्ति को देना है?")
        else:
            _ask(draft, f"{address}, everyone in {label} is on leave. Who else should do this?",
                 f"{address_hi}, {label} में सब छुट्टी पर हैं। ये किसे देना है?")
        return
    skipped_txt = f" {len(skipped)} on leave will be skipped." if skipped else ""
    skipped_hi = f" {len(skipped)} छुट्टी पर हैं, वो छूट जाएँगे।" if skipped else ""
    due_hi = _due_label_hi(draft["due_date"], draft["due_time"])
    _say(draft,
         f"{address}, this will go to {len(members)} {'person' if len(members) == 1 else 'people'} in {label}: {draft['title']}"
         + (f", {draft['due_label']}" if draft["due_label"] else "") + f".{skipped_txt} Shall I assign it?",
         f"{address_hi}, ये {label} के {len(members)} लोगों को जाएगा: {draft['title']}"
         + (f", {due_hi}" if due_hi else "") + f"।{skipped_hi} असाइन कर दूँ?")


def _staff_option(s) -> dict:
    return {"id": s.id, "name": s.name, "department": s.department, "on_leave": s.on_leave,
            "leave_until": s.leave_until.isoformat() if s.leave_until else None}


def _person_option(u) -> dict:
    return {"id": u.id, "name": u.spoken_name, "title": u.title_label}


def _prepare_people(draft: dict, cmd: dict, user: User, address: str, address_hi: str, *, default_to: bool = False,
                    group: str = "") -> None:
    """Who on the team the work, meeting or message is FOR: every name or job said ("Sunil", "accountant", "PA"), or a
    group ("accounts team", "sab ko"). A name heard slightly wrong that is clearly one person is taken and said back by
    its real name; two people with one name, or nobody with it, is asked once. default_to: a message with nobody named
    goes to the usual person (the MD's to the PA, anyone else's to the MD)."""
    names = _recipients_of(cmd)
    people, label = [], ""
    if group or (not names and cmd.get("team_name")):
        people, label = services.find_group(group or cmd.get("team_name") or "", exclude=user)
        if not people:
            _ask(draft, f"{address}, I couldn't find that team. Who should get this?", f"{address_hi}, वो टीम नहीं मिली। ये किसे देना है?")
            return
    for name in names:
        found = services.find_people(name)
        if found["status"] in ("known", "close"):
            people += [p for p in found["people"] if p.id not in {x.id for x in people}]
            continue
        if found["status"] == "ambiguous":
            options = " or ".join(found["options"])
            _ask(draft, f"{address}, which {name}: {options}?", f"{address_hi}, कौन से {name}: {' या '.join(found['options'])}?")
            draft["assignee_candidates"] = [_person_option(p) for p in found["people"]]
            return
        members, glabel = services.find_group(name, exclude=user)
        if members:
            people += [p for p in members if p.id not in {x.id for x in people}]
            label = label or glabel
            continue
        hint = f" Did you mean {found['options'][0]}?" if found["options"] else ""
        hint_hi = f" क्या आपका मतलब {found['options'][0]} था?" if found["options"] else ""
        _ask(draft, f"{address}, I don't know anyone called {name} on the team.{hint} Who should get this?",
             f"{address_hi}, टीम में {name} नाम का कोई नहीं है।{hint_hi} ये किसे देना है?")
        return
    if not people and default_to:
        try:
            people = services.message_recipients(user, "")
        except services.ServiceError:
            people = []
    if not people:
        _ask(draft, f"{address}, who should get this?", f"{address_hi}, ये किसे देना है?")
        return
    draft["assignees"] = [_person_option(p) for p in people]
    draft["group_label"] = label
    draft["pa_name"] = services.names_phrase(people)  # how the read-back names them (kept under the card's old key)
    off = [p for p in people if not p.is_active]
    if off:
        _ask(draft, f"{address}, {off[0].spoken_name}'s account is switched off.", f"{address_hi}, {off[0].spoken_name} का अकाउंट बंद है।")


def _prepare_delegation(draft: dict, cmd: dict, user: User, address: str, address_hi: str):
    """Resolve the person against the live TaskPanel directory, pick a category, pre-check with TaskPanel."""
    name = (cmd.get("staff_name") or "").strip()
    draft["categories"] = [{"key": c.key, "name": c.name, "department": c.department}
                           for c in services.categories_qs()]
    valid_keys = {c["key"] for c in draft["categories"]}
    suggested = (cmd.get("category_key") or "").strip()
    default = settings.TASKPANEL_DEFAULT_CATEGORY
    draft["category_key"] = suggested if suggested in valid_keys else (default if default in valid_keys or not valid_keys else "")
    if draft["priority"] == Priority.LOW:
        draft["priority"] = Priority.NORMAL  # TaskPanel has no Low priority
        draft["warnings"].append("TaskPanel has no Low priority, so this will be Normal.")

    matches, suggestions = services.resolve_staff(name)
    if len(matches) == 1:
        person = matches[0]
        draft["staff"] = _staff_option(person)
        draft["staff_candidates"] = [draft["staff"]]
    elif len(matches) > 1:
        draft["staff_candidates"] = [_staff_option(s) for s in matches]
        options = " or ".join(f"{s.name} from {s.department}" for s in matches[:3])
        options_hi = " या ".join(f"{s.department} वाले {s.name}" for s in matches[:3])
        _ask(draft, f"{address}, which {name}: {options}?", f"{address_hi}, कौन से {name}: {options_hi}?")
        return
    elif suggestions:
        draft["staff_candidates"] = [_staff_option(s) for s in suggestions]
        if len(suggestions) == 1:
            _ask(draft, f"{address}, did you mean {suggestions[0].name} from {suggestions[0].department}?",
                 f"{address_hi}, आपका मतलब {suggestions[0].department} वाले {suggestions[0].name} से था?")
        else:
            _ask(draft, f"{address}, I couldn't find {name}. Did you mean " + " or ".join(s.name for s in suggestions[:3]) + "?",
                 f"{address_hi}, {name} नहीं मिले। आपका मतलब " + " या ".join(s.name for s in suggestions[:3]) + " से था?")
        return
    else:
        if name:
            _ask(draft, f"{address}, I couldn't find {name} in the TaskPanel staff list. Who should do this?",
                 f"{address_hi}, {name} TaskPanel की स्टाफ़ लिस्ट में नहीं मिले। ये किसे देना है?")
        else:
            _ask(draft, f"{address}, who should I assign this to?", f"{address_hi}, ये किसे असाइन करूँ?")
        return

    if person.on_leave:
        until = tu.fmt_day(person.leave_until) if person.leave_until else "further notice"
        until_hi = tu.fmt_day_hi(person.leave_until) if person.leave_until else "अगली सूचना"
        draft["warnings"].append(f"{person.name} is on leave until {until}.")
        _ask(draft, f"{address}, {person.name} is on leave until {until}. Should someone else do this?",
             f"{address_hi}, {person.name} {until_hi} तक छुट्टी पर हैं। किसी और को दे दूँ?")
        return

    # Honesty about the staff door: in test mode, or not connected, the task is recorded here and waits.
    door = tp_client().describe()
    if door.get("mode") == "mock":
        draft["door_note"] = ("The staff app is in test mode on this server, so this stays in JARVIS and does not reach TaskPanel.",
                              "स्टाफ़ ऐप अभी टेस्ट मोड में है, इसलिए ये JARVIS में ही रहेगा, TaskPanel तक नहीं जाएगा।")
        draft["warnings"].append(draft["door_note"][0])
    elif not door.get("configured"):
        draft["door_note"] = ("The staff app is not connected to JARVIS yet, so this will wait here until it is.",
                              "स्टाफ़ ऐप अभी JARVIS से जुड़ा नहीं है, इसलिए ये यहीं इंतज़ार करेगा।")
        draft["warnings"].append(draft["door_note"][0])
    # Ask TaskPanel to check its own rules now (category/department, dates) — nothing is saved by this.
    link = services.user_link(user)
    if link is None:
        draft["warnings"].append("Your account is not linked to TaskPanel yet, so this cannot be assigned.")
        return
    due_at = None
    if draft["due_date"] and draft["due_time"]:
        due_at = tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))
    body = build_validate_body(
        category_key=draft["category_key"], title=draft["title"] or draft["transcript"][:120],
        description=draft["transcript"], assignee_key=person.external_id, priority=draft["priority"],
        due_at=due_at, due_date=draft["due_date"] or None,
    )
    try:
        checked = tp_client().validate(link, body)
        fitted = str(((checked or {}).get("normalized") or {}).get("category_key") or "")
        if fitted and fitted in valid_keys:
            draft["category_key"] = fitted  # the shelf the panel files it on for this person; the card shows it
    except TaskPanelError as err:
        if err.status == 422 and err.code != "due_in_past":
            draft["needs_clarification"] = True
            draft["question"] = f"{address}, {err.message}"
            draft["warnings"].append(err.message)
        elif err.status in (0, 429) or err.status >= 500:
            draft["warnings"].append("Could not pre-check with TaskPanel; it will check again when you assign.")


_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_TASK_INTENTS = {"create_task", "assign_to_staff", "assign_to_team", "assign_to_person", "meet_with_person",
                 "request_for_md", "needs_destination", "assign_to_pa", "meet_with_pa", "assign_to_manager"}


# ------------------------------------------------------------------ does it fit the diary?
def _clean_pending(pending) -> dict | None:
    """The card the phone (or the background brain) is holding. Untrusted: only the fields used here are checked."""
    if not isinstance(pending, dict) or not isinstance(pending.get("action"), str):
        return None
    p = dict(pending)
    p["due_date"] = _safe_date(str(p.get("due_date") or ""))
    p["due_time"] = _safe_time(str(p.get("due_time") or ""))
    p["kind"] = p.get("kind") if p.get("kind") in _KINDS else Kind.TASK
    p["title"] = str(p.get("title") or "")[:200]
    p["duration_minutes"] = int(p["duration_minutes"]) if isinstance(p.get("duration_minutes"), int) and p["duration_minutes"] > 0 else None
    p["changes"] = {k: (v if k == "duration_minutes" and isinstance(v, int) else str(v)) for k, v in (p.get("changes") or {}).items()
                    if k in _CHANGE_FIELDS} if isinstance(p.get("changes"), dict) else {}
    p["targets"] = [t for t in (p.get("targets") or []) if isinstance(t, dict) and isinstance(t.get("id"), str)] \
        if isinstance(p.get("targets"), list) else []
    if not p["targets"] and isinstance(p.get("target"), dict) and isinstance(p["target"].get("id"), str):
        p["targets"] = [p["target"]]
    p["schedule"] = p.get("schedule") if isinstance(p.get("schedule"), dict) else {}
    p["warnings"] = [str(w) for w in p.get("warnings") or []] if isinstance(p.get("warnings"), list) else []
    # What came in while this card waited (several things in one breath): further cards in line, and the names of
    # what was saved quietly meanwhile (said in one line once the card is settled).
    p["queue"] = [q for q in p.get("queue") if isinstance(q, dict) and isinstance(q.get("action"), str)][:MAX_ITEMS] \
        if isinstance(p.get("queue"), list) else []
    p["quiet"] = [str(x)[:160] for x in p.get("quiet") if isinstance(x, str)][:MAX_ITEMS] if isinstance(p.get("quiet"), list) else []
    return p


_BOOKABLE = {"private_task", "own_task", "person_meeting", "pa_self_task", "pa_meeting"}
# Items with a day and time whose repeat (the same words a moment later) is "already booked", not saved or questioned
# again: the bookable ones, and work for the MD (it sits in his diary now and would otherwise clash with itself).
_REPEATABLE = _BOOKABLE | {"md_request"}
DUPLICATE_WINDOW = timedelta(minutes=3)
ECHO_SECONDS = 20  # the same sentence again within this long is the pipeline repeating itself, not the person


def _just_saved(user: User, action: str, title: str, when: datetime | None, assignees: list | None = None) -> bool:
    """The same thing, saved by this person moments ago (a sentence heard twice, or said again because the answer
    was slow): it is not saved a second time."""
    since = timezone.now() - DUPLICATE_WINDOW
    action = {"pa_self_task": "own_task", "pa_meeting": "person_meeting", "pa_task": "person_task", "mg_task": "person_task"}.get(action, action)
    if action == "private_task":
        rows = PrivateTask.objects.filter(owner=user, created_at__gte=since)
    elif action == "own_task":
        rows = SharedTask.objects.filter(created_by=user, origin=SharedTask.Origin.SELF, created_at__gte=since)
    elif action in ("person_meeting", "person_task"):
        origin = SharedTask.Origin.MEET if action == "person_meeting" else SharedTask.Origin.GIVEN
        rows = SharedTask.objects.filter(created_by=user, origin=origin, created_at__gte=since)
        ids = [a.get("id") for a in (assignees or []) if isinstance(a, dict)]
        if ids:
            rows = rows.filter(assignee_user_id__in=ids)
    elif action == "md_request":
        rows = SharedTask.objects.filter(created_by=user, origin=SharedTask.Origin.GIVEN,
                                         assignee_type=SharedTask.Assignee.MD, created_at__gte=since)
    elif action == "arrange_request":
        # The same change to the same meeting asked of someone moments ago (or still waiting): asked once.
        target = assignees[-1] if assignees and isinstance(assignees[-1], dict) and assignees[-1].get("about") else None
        if not target:
            return False
        rows = SharedTask.objects.filter(created_by=user, origin=SharedTask.Origin.GIVEN, about_id=target["about"]) \
            .exclude(status__in=CLOSED_STATUSES)
        return rows.exists()
    elif action == "message":
        want = " ".join((title or "").split())
        ids = [a.get("id") for a in (assignees or []) if isinstance(a, dict)]
        return bool(want) and Alert.objects.filter(sender=user, ref_type="message", body=want, created_at__gte=since,
                                                   recipient_id__in=ids).exists()
    else:
        return False
    want = " ".join((title or "").lower().split())
    for row in rows:
        if " ".join((row.title or "").lower().split()) != want:
            continue
        if when is None or row.due_at is None or abs((row.due_at - when).total_seconds()) <= 120:
            return True
    return False


def _book_now(user: User, d: dict, full_text: str) -> dict:
    """Save one meeting or call of the speaker's own (or a meeting with the PA) exactly as the card holds it.
    Returns what was saved: {"title", "start", "minutes", "lead"}. Raises ServiceError."""
    prefs = services.get_prefs(user)
    kind = d.get("kind") if d.get("kind") in _KINDS else Kind.MEETING
    priority = d.get("priority") if d.get("priority") in _PRIORITIES else Priority.NORMAL
    exact = None
    if d.get("due_at"):
        try:
            exact = datetime.fromisoformat(str(d["due_at"]))
        except ValueError:
            exact = None
    start = exact or tu.combine_local(date.fromisoformat(d["due_date"]), time.fromisoformat(d["due_time"]))
    mins = int(d.get("duration_minutes") or 0) or int(prefs.get("meetingMinutes") or services.DEFAULT_MEETING_MINUTES)
    lead = int(d.get("remind_before_minutes") or 0) or services.default_remind_before(kind, priority, prefs)
    data = {"title": d["title"], "notes": d.get("notes") or "", "kind": kind, "priority": priority,
            "due_date": tu.to_local(start).date(), "due_time": tu.to_local(start).time(), "due_at": exact,
            "duration_minutes": mins, "remind_before_minutes": int(d.get("remind_before_minutes") or 0) or None,
            "announcement": d.get("announcement") or ""}
    action = d.get("action")
    refs = []
    if action == "private_task":
        task = services.create_private_task(user, data, source=PrivateTask.Source.VOICE)
        refs.append({"type": "private", "id": str(task.id)})
    elif action in ("own_task", "pa_self_task"):
        task = services.create_own_task(user, {**data, "description": full_text})
        refs.append({"type": "shared", "id": str(task.id)})
    elif action in ("person_meeting", "pa_meeting"):
        from . import actions  # noqa: PLC0415 — actions imports this module
        for person in actions._people_of(user, d):  # noqa: SLF001
            task = services.create_person_task(user, person, {**data, "description": full_text}, meeting=True)
            refs.append({"type": "shared", "id": str(task.id)})
        if not refs:
            raise services.ServiceError("no_person", "I don't know who the meeting is with.", 422)
    else:
        raise services.ServiceError("invalid", "this cannot be booked directly.", 422)
    return {"title": d["title"], "start": start, "minutes": mins, "lead": lead, "refs": refs}


def _apply_moves(user: User, moves: list) -> list[str]:
    """Move each meeting the plan names to its new start (the speaker's own). Returns the titles that could not be
    moved (changed elsewhere meanwhile), so the read-back can say so."""
    failed = []
    for m in moves[:12]:
        if not (isinstance(m, dict) and isinstance(m.get("id"), str)):
            continue
        d, t = _safe_date(str(m.get("due_date") or "")), _safe_time(str(m.get("due_time") or ""))
        if not (d and t):
            continue
        changes = {"due_date": date.fromisoformat(d), "due_time": time.fromisoformat(t)}
        try:
            if m.get("scope") == "private":
                task = PrivateTask.objects.get(id=m["id"], owner=user)
                services.update_private_task(user, m["id"], changes, task.version)
            else:
                task = SharedTask.objects.get(id=m["id"])
                services.change_shared_task(user, m["id"], changes, task.version)
        except (services.ServiceError, ObjectDoesNotExist, ValueError):
            failed.append(str(m.get("title") or "one meeting"))
    return failed


def _day_readback(user: User, day: date, from_time: datetime) -> tuple[str, str]:
    """The meetings and calls of that day from this moment on, as they now stand ("1:10 PM Board review, 1:40 PM …")."""
    rows = [c for c in scheduling.commitments(user, day) if c.get("kind") in (Kind.MEETING, Kind.CALL) and c["end"] > from_time]
    rows.sort(key=lambda c: c["start"])
    en = ", ".join(f"{tu.fmt_time(c['start'])} {c['title']}" for c in rows[:6])
    hi = ", ".join(f"{tu.fmt_time_hi(c['start'])} {c['title']}" for c in rows[:6])
    return en, hi


def _book_and_push(user: User, draft: dict, card: dict, moves: list, address: str) -> tuple[str, str] | None:
    """Book the new meeting where he said and move the others in order. Returns the done line (and its Hindi twin):
    the new one and where each moved one now is, nothing else (the whole day read back after every move was too
    much). None when it could not be booked: the draft then says why."""
    address_hi = services.address_hi_of(user)
    try:
        booked = _book_now(user, card, str(card.get("transcript") or ""))
    except (services.ServiceError, ValueError, KeyError) as exc:
        draft["action"] = "answer"
        _say(draft, f"Sorry {address}, I could not book that: {getattr(exc, 'message', 'it was not clear')}",
             f"माफ़ कीजिए {address_hi}, बुक नहीं हो पाई।")
        return None
    from . import actions  # noqa: PLC0415 — actions imports this module
    actions.remember_done(user, booked.get("refs") or [], booked["title"])
    draft["_refs"] = list(booked.get("refs") or [])
    failed = _apply_moves(user, moves)
    day = tu.to_local(booked["start"]).date()
    moved_en, moved_hi = [], []
    for m in moves:
        if not isinstance(m, dict) or str(m.get("title") or "") in failed:
            continue
        d, t = _safe_date(str(m.get("due_date") or "")), _safe_time(str(m.get("due_time") or ""))
        if not (d and t):
            continue
        at = tu.combine_local(date.fromisoformat(d), time.fromisoformat(t))
        same_day = date.fromisoformat(d) == day
        moved_en.append(f"{m['title']} moved to {tu.fmt_time(at) if same_day else _due_label(d, t)}")
        moved_hi.append(f"{m['title']} अब {tu.fmt_time_hi(at) if same_day else _due_label_hi(d, t)}")
    en = f"Booked: {booked['title']} at {tu.fmt_time(booked['start'])}."
    hi = f"बुक हो गई: {booked['title']} {tu.fmt_time_hi(booked['start'])}।"
    if moved_en:
        en += " " + "; ".join(moved_en) + "."
        hi += " " + "; ".join(moved_hi) + "।"
    evening = [str(m.get("title") or "") for m in moves if _safe_time(str(m.get("due_time") or "")) >= "19:00"]
    if evening:
        en += f" Note: {', '.join(evening)} now runs after office hours."
        hi += f" ध्यान दें: {', '.join(evening)} अब ऑफिस टाइम के बाद है।"
    if failed:
        en += f" I could not move {', '.join(failed)}; it was changed elsewhere."
        hi += f" {', '.join(failed)} नहीं हिल पाई, किसी और ने बदली थी।"
    return en, hi


def _quiet_label(it: dict) -> str:
    """One item named in a closing line: "Meeting with Verma (Wed 25 Nov at 10 AM)"."""
    if it.get("action") == "message":
        names = ", ".join(str(a.get("name") or "") for a in (it.get("assignees") or []) if isinstance(a, dict))
        return f"message to {names}" if names.strip(", ") else "a message"
    title = str(it.get("title") or "one item")
    label = it.get("due_label") or _due_label(_safe_date(str(it.get("due_date") or "")), _safe_time(str(it.get("due_time") or "")))
    return f"{title} ({label})" if label else title


def _hard_question(card: dict | None) -> bool:
    """Is this waiting card his own meeting or call over another, with its question still open? A move of his own
    meeting onto another ("CA wali ko 5 baje kar do" when 5 is taken) counts too (25 Nov 2026)."""
    if not isinstance(card, dict) or card.get("needs_clarification"):
        return False
    sched = card.get("schedule") if isinstance(card.get("schedule"), dict) else {}
    return bool(sched.get("hard") and sched.get("question") and (card.get("action") in _BOOKABLE or card.get("action") == "change_task"))


def _move_and_push(user: User, draft: dict, task, target: dict, title: str, due_date: str, due_time: str,
                   moves: list, address: str) -> tuple[str, str] | None:
    """Move his own meeting to the time he said and move the others in order (the move's twin of _book_and_push).
    Returns the done line and its Hindi twin ("Done: CA wali tomorrow at 5 PM. Meeting with Mehta moved to 5:30 PM."),
    or None when the item could not be moved (the draft then says why). One undo takes every move back."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    address_hi = services.address_hi_of(user)
    scope = target.get("scope") or ("private" if isinstance(task, PrivateTask) else "shared")
    before = {"due_date": task.due_date.isoformat() if task.due_date else "",
              "due_time": tu.to_local(task.due_at).strftime("%H:%M") if task.due_at else ""}
    if _apply_moves(user, [{"id": str(task.id), "scope": scope, "title": title, "due_date": due_date, "due_time": due_time}]):
        draft["action"] = "answer"
        _say(draft, f"{address}, I could not move {title}; it was changed elsewhere.", f"{address_hi}, {title} नहीं हिल पाई, किसी और ने बदली थी।")
        return None
    refs = [{"type": "moved", "scope": scope, "id": str(task.id), "before": before}]
    for m in moves:
        other = _target_task(m) if isinstance(m, dict) else None
        if other is not None:
            refs.append({"type": "moved", "scope": m.get("scope") or "shared", "id": str(other.id),
                         "before": {"due_date": other.due_date.isoformat() if other.due_date else "",
                                    "due_time": tu.to_local(other.due_at).strftime("%H:%M") if other.due_at else ""}})
    failed = _apply_moves(user, moves)
    actions.remember_done(user, refs, title)
    draft["_refs"] = refs
    at = tu.combine_local(date.fromisoformat(due_date), time.fromisoformat(due_time))
    en = f"Done: {title} {_due_label(due_date, due_time)}."
    hi = f"हो गया: {title} {_due_label_hi(due_date, due_time)}।"
    moved_en, moved_hi = [], []
    for m in moves:
        if not isinstance(m, dict) or str(m.get("title") or "") in failed:
            continue
        d, t = _safe_date(str(m.get("due_date") or "")), _safe_time(str(m.get("due_time") or ""))
        if not (d and t):
            continue
        same_day = date.fromisoformat(d) == at.date()
        when = tu.combine_local(date.fromisoformat(d), time.fromisoformat(t))
        moved_en.append(f"{m['title']} moved to {tu.fmt_time(when) if same_day else _due_label(d, t)}")
        moved_hi.append(f"{m['title']} अब {tu.fmt_time_hi(when) if same_day else _due_label_hi(d, t)}")
    if moved_en:
        en += " " + "; ".join(moved_en) + "."
        hi += " " + "; ".join(moved_hi) + "।"
    if failed:
        en += f" I could not move {', '.join(failed)}; it was changed elsewhere."
        hi += f" {', '.join(failed)} नहीं हिल पाई, किसी और ने बदली थी।"
    return en, hi


def _finish_draft(draft: dict, en: str, hi: str, lang: str) -> dict:
    draft["action"], draft["overrides"], draft["schedule"], draft["batch"] = "answer", {}, None, []
    draft["needs_clarification"], draft["question"], draft["question_hi"] = False, "", ""
    draft["queue"], draft["quiet"] = [], []
    _say(draft, en, hi)
    draft["speak_text"], draft["speak_lang"] = (hi, "hi") if lang == "hi" and hi else (en, "en")
    draft["done_reply"] = draft["done_speak"] = ""
    return draft


def _after_card(user: User, draft: dict, pending: dict, address: str, en: str, hi: str, settled: bool = True) -> dict:
    """The waiting card is settled (booked, or dropped): the rest said in the same breath, and anything that came in
    while it waited, follows. Clean items are saved now and named in one line; the next one that lands on another
    meeting is looked at afresh (the diary has changed) and becomes the next question, with the done line before it.
    One question at a time, nothing read twice, nothing left out."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
    quiet = [str(x) for x in (pending.get("quiet") or []) if isinstance(x, str)]
    queue = [q for q in (pending.get("queue") or []) if isinstance(q, dict)]
    refs = list(draft.pop("_refs", []) or [])
    failed: list[tuple[str, str]] = []
    if settled:
        batch = [b for b in (pending.get("batch") or []) if isinstance(b, dict)]
        clean = [b for b in batch if not (b.get("schedule") or {}).get("hard")]
        queue = [b for b in batch if (b.get("schedule") or {}).get("hard")] + queue
        if clean:
            r = actions.run_card(user, {**clean[0], "batch": clean[1:]})
            missed = {t for t, _m in r["failed"]}
            quiet += [_quiet_label(b) for b in clean if (b.get("title") or "one item") not in missed]
            failed += r["failed"]
            refs += r["undo"]
    while queue:
        nxt = queue.pop(0)
        if nxt.get("needs_clarification"):
            trial = dict(nxt)  # its own question (a name nobody knows): asked as it stands
        else:
            trial = _rebuilt(nxt, {})
            trial.update({"card_done": False, "booked": False, "undo": False, "saved_now": False})
            if trial.get("action") in _SLOT_ACTIONS:
                _advise_schedule(user, trial, address)
        sched = trial.get("schedule") or {}
        if trial.get("needs_clarification") or sched.get("question"):
            trial["queue"], trial["quiet"], trial["batch"] = queue, quiet, []
            trial["reply_language"], trial["saved_now"], trial["keep_card"] = lang, bool(refs), True
            q_en = trial.get("question") if trial.get("needs_clarification") else sched.get("question") or trial.get("spoken_reply") or ""
            q_hi = trial.get("question_hi") if trial.get("needs_clarification") else sched.get("question_hi") or ""
            trial["spoken_reply"] = f"{en} {q_en}".strip()
            trial["speak_text"], trial["speak_lang"] = (f"{hi} {q_hi}".strip(), "hi") if lang == "hi" and q_hi else (trial["spoken_reply"], "en")
            if refs:
                actions.remember_done(user, refs, pending.get("title") or "")
            return trial
        try:
            r = actions.run_card(user, trial)
        except (services.ServiceError, ObjectDoesNotExist, ValueError, KeyError) as exc:
            failed.append((trial.get("title") or "one item", getattr(exc, "message", "it could not be saved")))
            continue
        if r["failed"]:
            failed += r["failed"]
        else:
            quiet.append(_quiet_label(trial))
        refs += r["undo"]
    if quiet:
        en += f" The other {len(quiet)} saved too: {', '.join(quiet)}."
        hi += f" बाकी {len(quiet)} भी सेव हो गए: {', '.join(quiet)}।"
    if failed:
        names = "; ".join(f"{t} ({m.rstrip('.')})" for t, m in failed)
        en += f" Could not save: {names}."
        hi += f" ये नहीं हो पाए: {names}।"
    if refs:
        actions.remember_done(user, refs, pending.get("title") or "")
    draft["booked"], draft["card_done"], draft["undo"] = bool(settled or quiet), True, bool(refs)
    return _finish_draft(draft, en, hi, lang)


def _book_card(user: User, draft: dict, pending: dict, card: dict, address: str, note_en: str = "", note_hi: str = "") -> dict:
    """Book the waiting card as `card` now holds it (its time or length settled), then whatever follows it."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    address_hi = services.address_hi_of(user)
    try:
        booked = _book_now(user, card, str(card.get("transcript") or ""))
    except (services.ServiceError, ValueError, KeyError) as exc:
        draft["action"] = "answer"
        _say(draft, f"Sorry {address}, I could not book that: {getattr(exc, 'message', 'it was not clear')}",
             f"माफ़ कीजिए {address_hi}, बुक नहीं हो पाई।")
        return draft
    actions.remember_done(user, booked.get("refs") or [], booked["title"])
    draft["_refs"] = list(booked.get("refs") or [])
    d = tu.to_local(booked["start"])
    when_en = _due_label(d.date().isoformat(), d.strftime("%H:%M"))
    when_hi = _due_label_hi(d.date().isoformat(), d.strftime("%H:%M"))
    en = f"Booked: {booked['title']}, {when_en}, {tu.minutes_phrase(booked['minutes'])}.{note_en}"
    hi = f"बुक हो गई: {booked['title']}, {when_hi}, {tu.minutes_phrase_hi(booked['minutes'])} की।{note_hi}"
    return _after_card(user, draft, pending, address, en, hi)


# How he answers a clash question, in his own words. Which one he means: the one being added ("nayi wali", its name)
# or the one already there ("us", "wo", "purani", "doosri", its name); what to do with it: move it on, drop it, keep
# it short, keep it where it is. A name beats a pronoun. A bare "is" / "ye" / "isko" is the meeting JARVIS just named
# (the one already there) when he moves or drops it ("theek hai, isko aage kar do" = Sharma ji's moves; his rule,
# 24 Nov 2026), and the new one when he keeps it where he said ("isko yahin rakho"). Nobody named and no pronoun
# means the new one (the one he is adding is what bends, as he asked on 21 Nov).
_THIS_ONE = re.compile(r"\b(nayi|naya|nai|new one|the new|abhi wal[ai]|jo (?:abhi )?(?:add|bana|rakh) (?:kar )?rah[ai])\b", re.IGNORECASE)
_PRONOUN_ONE = re.compile(r"\b(is|isko|ise|isi|iska|ye|yeh|yah|this|this one)\b", re.IGNORECASE)
_OTHER_ONE = re.compile(r"\b(us|usko|use|usi|uska|wo|woh|that|that one|purani|purana|pehle wal[ai]|pehli wali|old one|the old|doosr[ai]|dusr[ai]|"
                        r"the other|other one|baaki|baki)\b", re.IGNORECASE)
_WHENEVER = re.compile(r"\b(kabhi bhi|kahin bhi|jab bhi|jab (?:main |mai )?free|jab time (?:ho|mile)|jab jagah|jahan jagah|jahan time|whenever|"
                       r"any ?time|any free|free (?:time|slot)|best time|next (?:free )?slot|koi (?:aur |bhi |dusra |doosra )?(?:time|slot)|"
                       r"dusre time|doosre time|aur time|aage (?:kabhi|kahin|jab)|later today|kal (?:ya|nahi to))\b", re.IGNORECASE)
_MOVE_WORDS = re.compile(r"\b(aage|age|shift|move|baad|badal|badlo|later|push|reschedule|adjust|khiska|postpone|aage karo|aage kar|kahin aur|kahi aur)\b", re.IGNORECASE)
_DROP_WORDS = re.compile(r"\b(hatao|hata do|hata|cancel|chhodo|chhod do|choddo|chodo|rehne do|mat rakho|mat karo|nahi chahiye|drop|delete|remove|skip|"
                         r"nikaal|nikal do)\b", re.IGNORECASE)
_HARD_DROP = re.compile(r"\b(hatao|hata do|hata|cancel|chhodo|chhod do|choddo|chodo|mat rakho|mat karo|nahi chahiye|drop|delete|remove|skip|"
                        r"nikaal|nikal do)\b", re.IGNORECASE)
_SHORT_WORDS = re.compile(r"\b(chhoti|choti|chhota|chota|short|shorter|minute|minutes|min|kam kar|small|half|aadhe|aadha)\b", re.IGNORECASE)
_KEEP_WORDS = re.compile(r"\b(yahin|wahi|wahin|same time|isi time|usi time|as it is|waise hi|hi rakho|hi rakh|keep (?:it )?(?:there|here)|"
                         r"dono rakho|dono rakh|both|overlap|same|pe hi|par hi|baje hi|hi chahiye|hi rakhn[ai]|hi hog[ai]|zaroori|has to be|must)\b", re.IGNORECASE)


def _title_hits(text: str, title: str) -> int:
    words = set(re.findall(r"\w+", (text or "").lower()))
    return sum(1 for w in _distinctive(title).split() if len(w) > 2 and w in words)


def _same_thing(a: str, b: str) -> bool:
    """Two titles that name the same thing ("Meeting with Khanna" / "Khanna ji ke saath meeting")."""
    x, y = _distinctive(a), _distinctive(b)
    return len(x) >= 3 and len(y) >= 3 and difflib.SequenceMatcher(None, x, y).ratio() >= 0.8


def _move_to_free_slot(user: User, draft: dict, item: dict, address: str, address_hi: str) -> None:
    """"Is meeting ko aage kabhi bhi rakh do", "jab free ho tab": the item goes to the first free time after where it
    now stands (today if there is room, else the next working day), at once, and he hears where it went."""
    from . import actions  # noqa: PLC0415 — actions imports this module
    task = _target_task(item)
    draft["action"], draft["needs_clarification"], draft["question"] = "answer", False, ""
    if task is None:
        _say(draft, f"{address}, I could not find that item any more.", f"{address_hi}, वो आइटम अब मिला नहीं।")
        return
    prefs = services.get_prefs(user)
    minutes = int(task.estimated_minutes or 0) or scheduling.minutes_for(task.kind, None)
    now = tu.now_local()
    start = task.scheduled_start or task.due_at
    floor = max(now, start + timedelta(minutes=1)) if start else now
    sug = scheduling.suggest(user, minutes=minutes, prefs=prefs, day=tu.to_local(floor).date(), not_before=floor, exclude_ids=[str(task.id)])
    if not sug:
        _say(draft, f"{address}, I found no free time for {task.title} in the coming days.", f"{address_hi}, अगले दिनों में {task.title} के लिए कोई खाली समय नहीं मिला।")
        return
    scope = item.get("scope") or ("private" if isinstance(task, PrivateTask) else "shared")
    before = {"due_date": task.due_date.isoformat() if task.due_date else "", "due_time": tu.to_local(task.due_at).strftime("%H:%M") if task.due_at else ""}
    failed = _apply_moves(user, [{"id": str(task.id), "scope": scope, "title": task.title, "due_date": sug["due_date"], "due_time": sug["due_time"]}])
    if failed:
        _say(draft, f"{address}, I could not move {task.title}; it was changed elsewhere.", f"{address_hi}, {task.title} नहीं हिल पाई, किसी और ने बदली थी।")
        return
    actions.remember_done(user, [{"type": "moved", "scope": scope, "id": str(task.id), "before": before}], task.title)
    draft["targets"], draft["target"], draft["booked"], draft["card_done"], draft["undo"] = [item], item, True, True, True
    when_en, when_hi = _due_label(sug["due_date"], sug["due_time"]), _due_label_hi(sug["due_date"], sug["due_time"])
    _say(draft, f"{task.title} moved to {when_en}.", f"{task.title} अब {when_hi}।")


_CLOCK_WORDS = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(baje|bje|बजे|am|pm|o'?clock)", re.IGNORECASE)


def _clock_hhmm(clock) -> str:
    hour, minute, suffix = int(clock.group(1)), int(clock.group(2) or 0), clock.group(3).lower()
    if suffix in ("am", "pm"):
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    elif hour <= 12:
        hour = hinglish_parser._hour_for_part(hour, None)  # noqa: SLF001 — the same business-hours reading as the parser
    return f"{hour:02d}:{minute:02d}" if 0 <= hour <= 23 and 0 <= minute <= 59 else ""


def _clash_position(text: str, other: str, new: str) -> tuple[str, str]:
    """Both meetings named in one breath ("Sharma ji ko 5 baje kar do, Mehta ji ko 4 baje rakho"; "CA wali ko 11 kar
    do aur Aman wali kahin aur adjust kar do"): clause by clause, the clause that names only the OTHER settles it:
    with a clock time, that is the other's new time; with a move or drop verb, the other moves on (its time is not
    said). A clause naming only the new one is its own time, the card's. When no clause settles it, the one named
    closest BEFORE the first clock time (or the verb) is the subject. Returns ("other" | "new" | "", "HH:MM" | "")."""
    low = text.lower()
    for clause in _CLAUSE_SPLIT.split(low):
        o, n = _title_hits(clause, other), _title_hits(clause, new)
        if o and not n:
            clock = _CLOCK_WORDS.search(clause)
            if clock:
                return "other", _clock_hhmm(clock)
            if _MOVE_WORDS.search(clause) or _WHENEVER.search(clause) or _DROP_WORDS.search(clause):
                return "other", ""
    clock = _CLOCK_WORDS.search(low)
    anchor = clock or _MOVE_WORDS.search(low) or _DROP_WORDS.search(low)
    if anchor is None:
        return "", ""

    def last_hit(title: str) -> int:
        best = -1
        for w in _distinctive(title).split():
            if len(w) <= 2:
                continue
            for m in re.finditer(r"\b" + re.escape(w) + r"\b", low):
                if m.start() < anchor.start():
                    best = max(best, m.start())
        return best

    o, n = last_hit(other), last_hit(new)
    if o < 0 and n < 0 or o == n:
        return "", ""
    return ("other" if o > n else "new"), (_clock_hhmm(clock) if clock is not None else "")


def _clash_subject(text: str, pending: dict, sched: dict) -> str:
    """"new" (the one being added), "other" (the one already there) or "" when the words name neither."""
    other = (sched.get("clashes") or [{}])[0].get("title") or ""
    o, n = _title_hits(text, other), _title_hits(text, pending.get("title") or "")
    if o and n:
        pos, _t = _clash_position(text, other, pending.get("title") or "")
        if pos:
            return pos
    if o != n:
        return "other" if o > n else "new"
    that, this = bool(_OTHER_ONE.search(text)), bool(_THIS_ONE.search(text))
    if that and not this:
        return "other"
    if this and not that:
        return "new"
    if not this and _PRONOUN_ONE.search(text):
        # "Isko" alone: the meeting JARVIS just named when it is moved or dropped, the new one when it is kept.
        moving = bool(_MOVE_WORDS.search(text) or _WHENEVER.search(text))
        if _KEEP_WORDS.search(text) and not moving:
            return "new"
        if moving or _DROP_WORDS.search(text):
            return "other"
    return ""


def _clash_way(text: str, cmd: dict, pending: dict, sched: dict) -> tuple[str, dict]:
    """What he wants done about the clash: ("move" | "push" | "fit" | "new_time" | "time_other" | "drop_new" |
    "drop_other", extra). His own words first (a name, a pronoun, a verb), then the model's reading of them, then the
    one way proposed aloud."""
    options = sched.get("options") if isinstance(sched.get("options"), dict) else {}
    picked = str(cmd.get("setting_value") or "").strip().lower()
    picked = picked if picked in {"fit", "push", "move"} else ""
    d, t = _safe_date(str(cmd.get("due_date") or "")), _safe_time(str(cmd.get("due_time") or ""))
    subject = _clash_subject(text, pending, sched)
    if subject == "other":
        # "Sharma ji ko 5 baje kar do, Mehta ji ko 4 baje rakho": the time said next to the other's name is the
        # other's new time, whatever time the model put in the command. "CA wali ko 11 kar do aur Aman wali kahin
        # aur adjust kar do": no time next to Aman, so the time in the command is the new one's own, and Aman moves on.
        _pos, near = _clash_position(text, (sched.get("clashes") or [{}])[0].get("title") or "", pending.get("title") or "")
        if near:
            t = near
        elif _pos == "other":
            d, t = "", ""
    moving = bool(_MOVE_WORDS.search(text) or _WHENEVER.search(text))
    same_time = (t and t == _safe_time(str(pending.get("due_time") or "")) and (not d or d == _safe_date(str(pending.get("due_date") or ""))))
    if same_time and subject != "other" and options.get("push"):
        return "push", {}   # "Mehta ji 4 pe hi": the time said again is insisted on, so the other one moves
    if d or t:
        return ("time_other" if subject == "other" else "new_time"), {"due_date": d, "due_time": t}
    keeping = bool(_KEEP_WORDS.search(text)) and not moving
    # "Usko wahin rehne do" keeps it where it is; "rehne do" alone, or any harder word, drops it.
    dropping = bool(_HARD_DROP.search(text)) or (bool(_DROP_WORDS.search(text)) and not keeping)
    if dropping and not moving:
        return ("drop_other" if subject == "other" else "drop_new"), {}
    if _SHORT_WORDS.search(text) and options.get("fit") and subject != "other" and not moving:
        return "fit", {}
    if subject == "other" and keeping:
        return "move", {}   # "usko wahin rehne do": the other stays, so the new one goes elsewhere (his words beat the model's reading)
    if subject == "other" and (moving or picked == "push"):
        return "push", {}
    if subject == "new" and keeping:
        return "push", {}   # "isko yahin rakho": this one stays, so the other moves on
    if subject == "new" and (moving or picked == "move"):
        return "move", {}
    if picked:
        return picked, {}
    if cmd.get("keep_original") or (_KEEP_WORDS.search(text) and not moving):
        return "push", {}
    if moving:
        return "move", {}
    default = sched.get("default") or ("move" if sched.get("suggested") else "push" if options.get("push") else "fit" if options.get("fit") else "")
    return default, {}


def _settle_clash(user: User, cmd: dict, text: str, pending: dict, sched: dict, address: str, draft: dict) -> dict:
    """His answer to "X is already there; shall I ...?" is carried out here and now: the new one is booked (where
    proposed, where he said, or shortened), or the other one moves or goes, and whatever else waited follows. The
    phone and the closed-app voice both get the finished line."""
    lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
    options = sched.get("options") if isinstance(sched.get("options"), dict) else {}
    other = (sched.get("clashes") or [{}])[0]
    asked = int(sched.get("asked") or 0)

    def again(lead_en: str = "", lead_hi: str = "") -> dict:
        back = dict(pending)
        q_en, q_hi = str(sched.get("question") or ""), str(sched.get("question_hi") or "")
        if asked >= 1:
            # Asked already: only the question itself again, never the whole situation read out once more (his
            # complaint, 25 Nov 2026: "it repeats the complete sentence again and again").
            q_en, q_hi = q_en.rsplit(". ", 1)[-1], q_hi.rsplit("। ", 1)[-1]
        q_en, q_hi = (lead_en + q_en).strip(), (lead_hi + q_hi).strip()
        back.update({"needs_clarification": False, "spoken_reply": q_en, "overrides": {}, "keep_card": True,
                     "schedule": {**sched, "asked": asked + 1}})
        back["speak_text"], back["speak_lang"] = (q_hi, "hi") if lang == "hi" and q_hi else (q_en, "en")
        return back

    if pending.get("action") == "change_task":
        return _settle_move_clash(user, cmd, text, pending, sched, address, draft, again)

    way, extra = _clash_way(text, cmd, pending, sched)
    title = pending.get("title") or "it"
    if way == "drop_new":
        return _after_card(user, draft, pending, address, f"Dropped {title}.", f"{title} छोड़ दिया।", settled=False)
    if way == "fit":
        mins = (options.get("fit") or {}).get("duration_minutes") if isinstance(options.get("fit"), dict) else None
        if not (isinstance(mins, int) and 5 <= mins <= 1440):
            return again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
        return _book_card(user, draft, pending, {**pending, "duration_minutes": mins}, address)
    if way == "push":
        if not options.get("push"):
            if other.get("priority") == Priority.URGENT:
                return again(f"{other.get('title') or 'That meeting'} is urgent and stays. ", f"{other.get('title') or 'वो मीटिंग'} अर्जेंट है, वो वहीं रहेगी। ")
            return again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
        lines = _book_and_push(user, draft, pending, options["push"], address)
        if lines is None:
            return draft
        return _after_card(user, draft, pending, address, *lines)
    if way == "move":
        offered = sched.get("suggested") or {}
        d, t = _safe_date(str(offered.get("due_date") or "")), _safe_time(str(offered.get("due_time") or ""))
        if not (d and t):
            return again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
        return _rebook(user, draft, pending, {"due_date": d, "due_time": t}, address, asked)
    if way == "new_time":
        cur_date = _safe_date(str(pending.get("due_date") or "")) or tu.today_local().isoformat()
        new = {"due_date": extra.get("due_date") or cur_date}
        if extra.get("due_time") or pending.get("due_time"):
            new["due_time"] = extra.get("due_time") or pending.get("due_time")
        return _rebook(user, draft, pending, new, address, asked)
    if way in ("time_other", "drop_other"):
        task = _target_task({"id": other.get("id"), "scope": other.get("scope")}) if other.get("id") else None
        if task is None:
            return again("I could not find that meeting. ", "वो मीटिंग मुझे मिली नहीं। ")
        if other.get("priority") == Priority.URGENT and way == "time_other":
            return again(f"{other.get('title')} is urgent and stays. ", f"{other.get('title')} अर्जेंट है, वो वहीं रहेगी। ")
        if way == "drop_other":
            done, _failed, requests = _cancel_now(user, [{"id": str(task.id), "scope": other.get("scope") or "shared", "title": other.get("title") or "",
                                                          "version": task.version, "status": task.status}])
            if not done:
                return again(f"I could not cancel {other.get('title')}. ", f"{other.get('title')} कैंसल नहीं हो पाई। ")
            return _book_card(user, draft, pending, dict(pending), address,
                              f" {other.get('title')} is cancelled (say undo to bring it back).", f" {other.get('title')} कैंसल कर दी (वापस लाने के लिए undo बोलिए)।")
        local = tu.to_local(task.due_at) if task.due_at else None
        d = extra.get("due_date") or (local.date().isoformat() if local else _safe_date(str(pending.get("due_date") or "")))
        t = extra.get("due_time") or (local.strftime("%H:%M") if local else "")
        if not (d and t):
            return again("At what time? ", "कितने बजे? ")
        move = {"id": str(task.id), "scope": other.get("scope") or "shared", "version": task.version, "title": other.get("title") or task.title,
                "due_date": d, "due_time": t}
        lines = _book_and_push(user, draft, pending, [move], address)
        if lines is None:
            return draft
        return _after_card(user, draft, pending, address, *lines)
    return again()


def _settle_move_clash(user: User, cmd: dict, text: str, pending: dict, sched: dict, address: str, draft: dict, again) -> dict:
    """His answer when the meeting he is MOVING lands on another ("CA wali ko 5 baje kar do", and 5 is Mehta ji's):
    a plain yes takes what was proposed (the other moves on); "koi baat nahi, Mehta wali kahin aur adjust kar do" =
    push; "usko wahin rehne do" / the offered time = the moved one goes to the next free time instead; a new time =
    looked at again; "rehne do" = nothing moves. Done at once, both moves in one line, one undo."""
    lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
    options = sched.get("options") if isinstance(sched.get("options"), dict) else {}
    other = (sched.get("clashes") or [{}])[0]
    asked = int(sched.get("asked") or 0)
    target = (pending.get("targets") or [{}])[0]
    task = _target_task(target)
    if task is None:
        return again("I could not find that meeting any more. ", "वो मीटिंग अब मिली नहीं। ")
    changes = pending.get("changes") if isinstance(pending.get("changes"), dict) else {}
    local = tu.to_local(task.due_at) if task.due_at else None
    d0 = _safe_date(str(changes.get("due_date") or "")) or (local.date().isoformat() if local else (task.due_date.isoformat() if task.due_date else ""))
    t0 = _safe_time(str(changes.get("due_time") or "")) or (local.strftime("%H:%M") if local else "")
    title = str(target.get("title") or task.title)
    shim = {**pending, "title": title, "due_date": d0, "due_time": t0}
    way, extra = _clash_way(text, cmd, shim, sched)

    def finish(moves: list, new_d: str = d0, new_t: str = t0, note_en: str = "", note_hi: str = "") -> dict:
        lines = _move_and_push(user, draft, task, target, title, new_d, new_t, moves, address)
        if lines is None:
            return draft
        return _after_card(user, draft, pending, address, lines[0] + note_en, lines[1] + note_hi)

    if way == "drop_new":
        return _after_card(user, draft, pending, address, f"Okay, {title} stays where it is.", f"ठीक है, {title} वहीं रहेगी।", settled=False)
    if way == "push":
        if not options.get("push"):
            if other.get("priority") == Priority.URGENT:
                return again(f"{other.get('title') or 'That meeting'} is urgent and stays. ", f"{other.get('title') or 'वो मीटिंग'} अर्जेंट है, वो वहीं रहेगी। ")
            return again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
        return finish(options["push"])
    if way == "move":
        offered = sched.get("suggested") or {}
        d, t = _safe_date(str(offered.get("due_date") or "")), _safe_time(str(offered.get("due_time") or ""))
        if not (d and t):
            return again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
        return finish([], d, t)
    if way == "new_time":
        d, t = extra.get("due_date") or d0, extra.get("due_time") or t0
        trial = {**pending, "changes": {**changes, "due_date": d, "due_time": t}, "schedule": None}
        _advise_schedule(user, trial, address, asked=asked + 1)
        t_sched = trial.get("schedule") or {}
        if t_sched.get("clashes") and t_sched.get("question") and asked < MAX_SCHEDULE_QUESTIONS:
            trial["reply_language"], trial["keep_card"] = lang, True
            hi = t_sched.get("question_hi") or ""
            trial["speak_text"], trial["speak_lang"] = (hi, "hi") if lang == "hi" and hi else (trial["spoken_reply"], "en")
            return trial
        return finish([], d, t)
    if way == "fit":
        return again("A moved meeting keeps its length. ", "हिलाई हुई मीटिंग की लंबाई वही रहती है। ")
    if way in ("time_other", "drop_other"):
        other_task = _target_task({"id": other.get("id"), "scope": other.get("scope")}) if other.get("id") else None
        if other_task is None:
            return again("I could not find that meeting. ", "वो मीटिंग मुझे मिली नहीं। ")
        if way == "drop_other":
            done, _failed, _requests = _cancel_now(user, [{"id": str(other_task.id), "scope": other.get("scope") or "shared",
                                                            "title": other.get("title") or "", "version": other_task.version, "status": other_task.status}])
            if not done:
                return again(f"I could not cancel {other.get('title')}. ", f"{other.get('title')} कैंसल नहीं हो पाई। ")
            return finish([], note_en=f" {other.get('title')} is cancelled (say undo to bring it back).",
                          note_hi=f" {other.get('title')} कैंसल कर दी (वापस लाने के लिए undo बोलिए)।")
        if other.get("priority") == Priority.URGENT:
            return again(f"{other.get('title')} is urgent and stays. ", f"{other.get('title')} अर्जेंट है, वो वहीं रहेगी। ")
        olocal = tu.to_local(other_task.due_at) if other_task.due_at else None
        d = extra.get("due_date") or (olocal.date().isoformat() if olocal else d0)
        t = extra.get("due_time") or (olocal.strftime("%H:%M") if olocal else "")
        if not (d and t):
            return again("At what time? ", "कितने बजे? ")
        move = {"id": str(other_task.id), "scope": other.get("scope") or "shared", "version": other_task.version,
                "title": other.get("title") or other_task.title, "due_date": d, "due_time": t}
        return finish([move])
    return again()


def _rebook(user: User, draft: dict, pending: dict, new: dict, address: str, asked: int) -> dict:
    """The waiting card at a new day / time: looked at again (the diary may have changed since), then booked, or asked
    about once more when that time is taken as well."""
    trial = _rebuilt(pending, new)
    _advise_schedule(user, trial, address, asked=asked + 1)
    t_sched = trial.get("schedule") or {}
    if t_sched.get("clashes") and t_sched.get("question") and (asked < MAX_SCHEDULE_QUESTIONS or t_sched.get("hard")):
        lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
        trial["reply_language"], trial["keep_card"] = lang, True
        hi = t_sched.get("question_hi") or ""
        trial["speak_text"], trial["speak_lang"] = (hi, "hi") if lang == "hi" and hi else (trial["spoken_reply"], "en")
        return trial
    trial["schedule"] = None
    return _book_card(user, draft, pending, trial, address)


def _prepare_message(user: User, cmd: dict, draft: dict, exact_at, address: str, address_hi: str) -> None:
    """"Sunil ko bolo client aa gaye", "Mansi aur Himanshu ko bata do meeting 5 baje hai", "sab ko message bhejo ki
    kal office band hai": a message (never a task: nothing to tick off) to one person, several, or a group, now or at
    the moment said. A long message (minutes of speaking) is kept whole. JARVIS sends it at once (see _auto_save);
    with nobody named it goes to the usual person (the MD's to the PA, anyone else's to the MD)."""
    draft["action"] = "message"
    text = " ".join(str(cmd.get("notes") or cmd.get("title") or "").split())[:services.MESSAGE_MAX_CHARS]
    draft["message"] = text
    draft["title"] = draft["title"] or text[:80]
    if not text:
        _ask(draft, f"{address}, what should the message say?", f"{address_hi}, संदेश में क्या कहूँ?")
        return
    if exact_at is None and draft.get("due_date") and draft.get("due_time"):
        when = tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))
        if when <= tu.now_local() + timedelta(seconds=30):
            draft["due_date"], draft["due_time"], draft["due_label"] = "", "", ""  # a moment already here: now
    _prepare_people(draft, cmd, user, address, address_hi, default_to=True,
                    group=str(cmd.get("team_name") or "") if not _recipients_of(cmd) else "")


def _swap_of(cmd: dict, matches: list[dict]):
    """Two timed items the speaker wants to exchange ("Aman wali abhi aur Sharma wali baad mein"): ((a, a's time),
    (b, b's time)), or None when this is not a swap of exactly two timed items."""
    if str(cmd.get("setting_value") or "").strip().lower() != "swap" or len(matches) != 2:
        return None
    pairs = []
    for m in matches:
        task = _target_task(m)
        when = (task.scheduled_start or task.due_at) if task is not None else None
        if not when:
            return None
        pairs.append((m, when))
    return pairs[0], pairs[1]


def _target_task(t: dict):
    try:
        if t.get("scope") == "private":
            return PrivateTask.objects.get(id=t["id"])
        return SharedTask.objects.select_related("staff").get(id=t["id"])
    except (ObjectDoesNotExist, ValueError, KeyError, TypeError):
        return None


def _slot_of(user: User, draft: dict):
    """(whose diary, kind, due_date, due_time, minutes, ids to leave out, that person) for what the draft adds or
    moves. whose: "self", "person" (someone the speaker gives it to) or "md" (a request for the MD's time)."""
    whose = _SLOT_ACTIONS.get(draft.get("action", ""))
    if not whose:
        return None
    subject = user
    if draft["action"] in ("change_task", "arrange_request"):
        targets = draft.get("targets") or []
        changes = draft.get("changes") or {}
        if len(targets) != 1 or not ({"due_date", "due_time"} & changes.keys()):
            return None
        task = _target_task(targets[0])
        if task is None or (isinstance(task, PrivateTask) and task.owner_id != user.id):
            return None  # someone else's personal item is never looked at (the card is the phone's: untrusted)
        if isinstance(task, SharedTask):
            if task.assignee_type == SharedTask.Assignee.STAFF:
                return None  # a staff member's diary is not ours to judge
            if task.assignee_user_id and task.assignee_user_id != user.id and task.origin not in services.MEET_ORIGINS:
                whose, subject = "person", task.assignee_user
        local = tu.to_local(task.due_at) if task.due_at else None
        due_date = _safe_date(changes.get("due_date") or "") or (local.date().isoformat() if local else
                                                                  task.due_date.isoformat() if task.due_date else "")
        due_time = _safe_time(changes.get("due_time") or "") or (local.strftime("%H:%M") if local else "")
        kind = changes.get("kind") if changes.get("kind") in _KINDS else task.kind
        return whose, kind, due_date, due_time, task.estimated_minutes, [str(task.id)], subject
    if whose == "md":
        subject = services.get_md()
    elif draft.get("action") == "person_meeting":
        # A meeting with people on the team: everyone's diary, the speaker's included (see _advise_schedule).
        ids = [a.get("id") for a in (draft.get("assignees") or []) if isinstance(a, dict)]
        others = [p for p in User.objects.filter(id__in=ids, is_active=True) if p.id != user.id]
        subject = [user] + others if others else user
    elif whose == "person":
        ids = [a.get("id") for a in (draft.get("assignees") or []) if isinstance(a, dict)]
        if len(ids) != 1:
            return None  # a task for several people is given whatever their diaries hold: nobody's slot in particular
        subject = User.objects.filter(id=ids[0]).first()
        if subject is None:
            return None
    return whose, draft.get("kind") or Kind.TASK, draft.get("due_date") or "", draft.get("due_time") or "", \
        draft.get("duration_minutes"), [], subject


def _may_know(user: User, person: User, c: dict) -> bool:
    """May the speaker be told WHAT this clash in `person`'s diary is? Their own diary: yes. Anyone else's private item
    or routine block (gym, doctor): never. The MD's diary, to anyone but the MD: only that he is busy, never with
    what (15 Dec 2026: the MD's private work must never reach the PA). Someone else's official work: yes."""
    if person is None or person.id == user.id:
        return True
    if c.get("routine") or c.get("private"):
        return False
    return not (person.is_md and not user.is_md)


def _insert_notes(reply: str, notes: list[str], hindi: bool = False) -> str:
    """Put short notes before the closing question of a reply ("... Shall I save it?")."""
    if not notes:
        return reply
    text = " ".join(notes)
    end = "।" if hindi else "."
    m = re.match(rf"^(.*[{end}!])\s+([^{end}!?]*\?)\s*$", reply.strip(), re.S)
    if m:
        return f"{m.group(1)} {text} {m.group(2)}"
    return f"{reply.strip()} {text}".strip()


def _advise_schedule(user: User, draft: dict, address: str, asked: int = 1) -> None:
    """Look at the diary before a timed item is saved or moved: clash -> offer the next free slot; a meeting or call
    with no time -> offer one; a very full day or a weekly off -> say so. The draft keeps the user's own words;
    only the spoken question changes, and nothing is moved until he answers."""
    if draft.get("needs_clarification"):
        return
    slot = _slot_of(user, draft)
    if not slot:
        return
    whose, kind, due_date, due_time, minutes, exclude, subject = slot
    if not due_date and kind not in (Kind.MEETING, Kind.CALL):
        return  # a task with no day needs no slot
    if subject is None:
        return
    if isinstance(subject, list):
        # A meeting with others: when the speaker's own diary is clear (or there are several others), everyone's
        # diary is read together and the time offered is free for all; the speaker's own clash keeps the usual
        # choices (keep it short, move the others, move this one).
        own = scheduling.review(user, kind=kind, due_date=due_date, due_time=due_time, minutes=minutes,
                                prefs=services.get_prefs(user), exclude_ids=exclude) if due_date and due_time else {}
        own_clash = any(c.get("routine") or c.get("kind") in (Kind.MEETING, Kind.CALL) for c in own.get("clashes") or [])
        if len(subject) > 2 or not own_clash:
            _advise_group(user, draft, address, subject, kind, due_date, due_time, minutes, exclude, asked)
            return
        subject = user
    prefs = services.get_prefs(subject)
    if not minutes and kind == Kind.MEETING:
        # No length said: the person's usual meeting length (what the confirmation tells him), not a fixed hour.
        minutes = int(prefs.get("meetingMinutes") or 0) or None
        if minutes and whose == "self" and draft["action"] not in ("change_task", "arrange_request") and not draft.get("duration_minutes"):
            draft["duration_minutes"] = minutes  # saved with the length the diary was checked for
    review = scheduling.review(subject, kind=kind, due_date=due_date, due_time=due_time, minutes=minutes, prefs=prefs,
                               exclude_ids=exclude)
    # Only being in two places at once is a clash: a meeting or a call over another meeting, call or fixed routine
    # block. A task, a payment or a follow-up never is, for anyone (the MD, the PA, or work handed to the PA): it is
    # given and saved whatever the diary holds, and nothing that is only a task stands in a meeting's way.
    if kind in (Kind.MEETING, Kind.CALL):
        if review.get("clashes"):
            review["clashes"] = [c for c in review["clashes"] if c.get("routine") or c.get("kind") in (Kind.MEETING, Kind.CALL)]
            if not review["clashes"]:
                review["suggested"] = None
    else:
        review["clashes"], review["suggested"] = [], None
    def hidden(x: dict) -> bool:
        # The team only ever hears that the MD is busy, never with what; nobody hears what is in anyone else's private
        # items or routine (15 Dec 2026: the PA moving one of the MD's meetings heard his personal item's name).
        return whose == "md" or not _may_know(user, subject, x)

    pa_name = subject.spoken_name  # the person whose diary it is, when it is someone else's
    address_hi = services.address_hi_of(user)
    sir, sir_hi = services.md_address(), services.md_address_hi()
    is_move = draft["action"] in ("change_task", "arrange_request")
    item = (draft.get("targets") or [{}])[0].get("title", "") if is_move else draft.get("title", "")
    item = item or "this"
    if whose == "person" and not is_move:
        item = f"{item} for {pa_name}"
    d = date.fromisoformat(due_date) if due_date else None
    day_en = tu.fmt_day(d) if d else ""
    day_cap = day_en[:1].upper() + day_en[1:]
    day_hi = tu.fmt_day_hi(d) if d else ""
    when_en = _due_label(due_date, due_time)
    when_hi = f"{day_hi} {tu.fmt_time_hi(tu.combine_local(d, time.fromisoformat(due_time)))}" if d and due_time else day_hi

    sug = review.get("suggested")
    alt_en = alt_hi = ""
    if sug:
        s_local = tu.to_local(sug["start"])
        alt_en = tu.fmt_time(sug["start"]) if sug["same_day"] or not d else f"{tu.fmt_day(s_local.date())} at {tu.fmt_time(sug['start'])}"
        alt_hi = tu.fmt_time_hi(sug["start"]) if sug["same_day"] or not d else f"{tu.fmt_day_hi(s_local.date())} {tu.fmt_time_hi(sug['start'])}"

    notes_en, notes_hi, warnings = [], [], []
    load = review.get("load") or {}
    if load.get("heavy"):
        n = load["count"]
        who = {"self": "", "person": f"{pa_name} ", "md": f"{sir} "}[whose]
        if whose == "self":
            warnings.append(f"{day_cap} already has {n} items")  # shown, not said
        else:
            warnings.append(f"{who}{day_en} is already a full day")  # no count: it would include their private items
    if review.get("off_day"):
        notes_en.append(f"{day_cap} is a weekly off.")
        notes_hi.append(f"{day_hi} छुट्टी का दिन है।")
        warnings.append(f"{day_cap} is a weekly off")

    question_en = question_hi = ""
    options: dict = {}   # fit / push / move, when a new meeting lands on an existing one
    clashes = review.get("clashes") or []
    if whose == "self" and not is_move and d and kind in (Kind.MEETING, Kind.CALL):
        twin = _similar_item(subject, draft.get("title", ""), d, {c.get("id") for c in clashes}, kinds=(Kind.MEETING, Kind.CALL))
        if twin:
            notes_en.append(f"You already have {twin} {day_en}.")
            notes_hi.append(f"{twin} {day_hi} पहले से है।")
            warnings.append(f"Similar item already on that day: {twin}")
    if clashes:
        # A meeting in the way matters more than a routine block at the same moment (lunch can bend; he cannot be in
        # two meetings): the question is about the meeting, and the routine block is mentioned beside it.
        c = next((x for x in clashes if not x.get("routine")), clashes[0])
        block = next((x for x in clashes if x.get("routine")), None)
        if block and block is not c and not hidden(block):
            notes_en.append(f"That is during {block['title']} too.")
            notes_hi.append(f"उस समय {block['title']} भी है।")
        span = f"{tu.fmt_time(c['start'])}–{tu.fmt_time(c['end'])}"
        if hidden(c):
            busy_en, busy_hi = (sir, sir_hi) if subject.is_md else (pa_name, pa_name)
            head_en = f"{address}, {item} {when_en}: {busy_en} is busy then ({span})."
            head_hi = f"{address_hi}, {when_hi} {item}: {busy_hi} उस समय बिज़ी हैं।"
            warnings.append(f"{busy_en} is busy {span}")
        else:
            has = {"self": "you already have", "person": f"{pa_name} already has"}.get(whose, "there is already")
            head_en = f"{address}, {item} {when_en}: {has} {c['title']} then."
            head_hi = f"{address_hi}, {when_hi} {item}: उस समय {c['title']} पहले से है।"
            warnings.append(f"Overlaps with {c['title']} ({span})")
        urgent_there = c.get("priority") == Priority.URGENT and not c.get("routine")
        if urgent_there and whose == "self":
            # An urgent meeting in the way is said out loud and never moved: the new one bends around it.
            head_en = f"{address}, {item} {when_en}: you have an URGENT meeting then, {c['title']} at {tu.fmt_time(c['start'])}; that stays."
            head_hi = f"{address_hi}, {when_hi} {item}: उस समय आपकी अर्जेंट मीटिंग {c['title']} है ({tu.fmt_time_hi(c['start'])}); वो वहीं रहेगी।"
            warnings.append(f"Urgent meeting then: {c['title']} ({span})")
        # The one that would move is NAMED in the question ("shall I put Mehta ji's at 5?"): a bare "it" left him
        # asking "kisko?" (24 Nov 2026).
        new_name = (draft.get("title") or "").strip() or "it"
        tail_en = f" Shall I put {new_name} at {alt_en} instead?" if sug else " Shall I save it anyway?"
        tail_hi = f" {new_name} {alt_hi} रख दूँ?" if sug else " फिर भी सेव कर दूँ?"
        default = ""
        # His own new meeting or call over one already there. Every way out stays on the card (keep it short, move the
        # other, put this one elsewhere) so any of them can be asked for in his own words; ONE is proposed aloud and a
        # plain yes takes it. The one being added is the one that bends (the next free time); only when the new one is
        # urgent does the other move on. Three choices read out in a row were the confusion he complained of (Nov 2026).
        moving_own = is_move and draft["action"] == "change_task"
        if whose == "self" and (not is_move or moving_own) and d and due_time and not c.get("routine"):
            new_start = tu.combine_local(d, time.fromisoformat(due_time))
            new_end = new_start + timedelta(minutes=review.get("minutes") or 30)
            gap = int((c["start"] - new_start).total_seconds() // 60)
            # By priority: an urgent meeting already there is never pushed (push_plan refuses).
            plan = scheduling.push_plan(subject, new_start, new_end, prefs, exclude)
            new_urgent = draft.get("priority") == Priority.URGENT
            if gap >= 5 and not moving_own:
                options["fit"] = {"duration_minutes": gap}
            if plan:
                options["push"] = [{k: m[k] for k in ("id", "scope", "version", "title", "due_date", "due_time")} for m in plan]
            if sug:
                options["move"] = {"due_date": sug["due_date"], "due_time": sug["due_time"]}
            if plan and (new_urgent or moving_own):
                # He chose this time for the meeting he is moving: the one already there moves on (25 Nov 2026).
                default = "push"
            elif sug:
                default = "move"
            elif plan:
                default = "push"
            elif gap >= 5:
                default = "fit"
            if urgent_there:
                head_en = f"{address}, {item} {when_en}: you have an URGENT meeting then, {c['title']} at {tu.fmt_time(c['start'])}; that stays."
                head_hi = f"{address_hi}, {when_hi} {item}: उस समय आपकी अर्जेंट मीटिंग {c['title']} है ({tu.fmt_time_hi(c['start'])}); वो वहीं रहेगी।"
            else:
                head_en = f"{address}, {item} {when_en}: you already have {c['title']} at {tu.fmt_time(c['start'])}."
                head_hi = f"{address_hi}, {when_hi} {item}: {tu.fmt_time_hi(c['start'])} {c['title']} पहले से है।"
            if default == "push":
                more_en = f" (and {len(plan) - 1} more after it)" if len(plan) > 1 else ""
                more_hi = f" (और उसके बाद {len(plan) - 1} और)" if len(plan) > 1 else ""
                why_en, why_hi = (" This one is urgent:", " ये अर्जेंट है:") if new_urgent else ("", "")
                tail_en = f"{why_en} {'shall' if why_en else 'Shall'} I move {plan[0]['title']} to {tu.fmt_time(plan[0]['start'])}{more_en}?"
                tail_hi = f"{why_hi} {plan[0]['title']} को {tu.fmt_time_hi(plan[0]['start'])} कर दूँ{more_hi}?"
            elif default == "move":
                tail_en = f" Shall I put {new_name} at {alt_en}?"
                tail_hi = f" {new_name} {alt_hi} रख दूँ?"
            elif default == "fit":
                tail_en = f" Shall I keep it to {tu.minutes_phrase(gap)}?"
                tail_hi = f" इसे {tu.minutes_phrase_hi(gap)} की रखूँ?"
        question_en = _insert_notes(head_en + tail_en, notes_en)
        question_hi = _insert_notes(head_hi + tail_hi, notes_hi, hindi=True)
    elif review.get("needs_slot") and sug:
        s_en, e_en = tu.fmt_time(sug["start"]), tu.fmt_time(sug["end"])
        s_hi, e_hi = tu.fmt_time_hi(sug["start"]), tu.fmt_time_hi(sug["end"])
        s_day = tu.to_local(sug["start"]).date()
        free = {"self": "you're free", "person": f"{pa_name} is free", "md": f"{sir} is free"}[whose]
        free_hi = {"self": "आप", "person": pa_name, "md": sir_hi}[whose]
        if d:
            head_en = f"{address}, {item} {day_en}: {free} {s_en}–{e_en}. Shall I put it at {s_en}?"
            head_hi = f"{address_hi}, {day_hi} {free_hi} {s_hi} से {e_hi} तक फ्री हैं। {s_hi} रख दूँ?"
        else:
            head_en = f"{address}, {item}: {free} {tu.fmt_day(s_day)} {s_en}–{e_en}. Shall I put it then?"
            head_hi = f"{address_hi}, {tu.fmt_day_hi(s_day)} {free_hi} {s_hi} से {e_hi} तक फ्री हैं। तब रख दूँ?"
        question_en = _insert_notes(head_en, notes_en)
        question_hi = _insert_notes(head_hi, notes_hi, hindi=True)

    draft["schedule"] = {
        "for": whose,
        "asked": asked,
        "question": question_en,
        "question_hi": question_hi,
        "notes": notes_en,
        "notes_hi": notes_hi,
        # The meeting in the way, with what is needed to move or cancel it when he says so by name ("SBI wali aage
        # karo", "Mehta wali hata do"); the team only ever hears that the MD is busy, never with what.
        "clashes": [{"title": "" if hidden(c) else c["title"], "start": c["start"].isoformat(), "end": c["end"].isoformat(),
                     "label": f"{tu.fmt_time(c['start'])}–{tu.fmt_time(c['end'])}",
                     **({} if hidden(c) or c.get("routine") else {"id": c.get("id", ""), "scope": c.get("scope", ""), "kind": c.get("kind", ""),
                                                                 "priority": c.get("priority", ""), "version": c.get("version")})}
                    for c in clashes[:3]],
        "suggested": ({"due_date": sug["due_date"], "due_time": sug["due_time"], "label": alt_en} if sug else None),
        "options": options,
        "default": default if clashes else "",   # the one way out proposed aloud; a plain yes takes it
        # His own meeting or call over another one: never saved like this, whatever is said (he must pick a way out).
        "hard": bool(whose == "self" and kind in (Kind.MEETING, Kind.CALL) and any(not c.get("routine") for c in clashes)),
        "load": {"count": load.get("count", 0) if whose == "self" else 0, "heavy": bool(load.get("heavy"))} if load else None,
        "off_day": bool(review.get("off_day")),
        "base_reply": draft.get("spoken_reply", ""),
    }
    draft["warnings"] = list(draft.get("warnings") or []) + warnings
    if question_en:
        draft["spoken_reply"] = question_en
    elif notes_en and draft.get("spoken_reply"):
        draft["spoken_reply"] = _insert_notes(draft["spoken_reply"], notes_en)


def _advise_group(user: User, draft: dict, address: str, people: list, kind: str, due_date: str, due_time: str,
                  minutes: int | None, exclude: list, asked: int) -> None:
    """A meeting with two or more of the team: everyone's diary is looked at together. Whoever is busy is named
    (the MD only as busy, never with what); the time offered is the first one free for all of them. Nothing moves
    until the speaker answers."""
    address_hi = services.address_hi_of(user)
    sir, sir_hi = services.md_address(), services.md_address_hi()
    prefs_by_user = {p.id: services.get_prefs(p) for p in people}
    if not minutes and kind == Kind.MEETING:
        minutes = int(prefs_by_user[user.id].get("meetingMinutes") or 0) or None
        if minutes and not draft.get("duration_minutes"):
            draft["duration_minutes"] = minutes
    review = scheduling.review_group(people, kind=kind, due_date=due_date, due_time=due_time, minutes=minutes,
                                     prefs_by_user=prefs_by_user, exclude_ids=exclude)
    # Only a meeting or a call (or a fixed routine block) stands in a meeting's way.
    clashes = [c for c in review.get("clashes") or [] if c.get("routine") or c.get("kind") in (Kind.MEETING, Kind.CALL)]
    sug = review.get("suggested")
    d = date.fromisoformat(due_date) if due_date else None
    day_en = tu.fmt_day(d) if d else ""
    day_hi = tu.fmt_day_hi(d) if d else ""
    when_en = _due_label(due_date, due_time)
    when_hi = f"{day_hi} {tu.fmt_time_hi(tu.combine_local(d, time.fromisoformat(due_time)))}" if d and due_time else day_hi
    alt_en = alt_hi = ""
    if sug:
        s_local = tu.to_local(sug["start"])
        alt_en = tu.fmt_time(sug["start"]) if sug["same_day"] or not d else f"{tu.fmt_day(s_local.date())} at {tu.fmt_time(sug['start'])}"
        alt_hi = tu.fmt_time_hi(sug["start"]) if sug["same_day"] or not d else f"{tu.fmt_day_hi(s_local.date())} {tu.fmt_time_hi(sug['start'])}"
    item = draft.get("title") or "the meeting"
    who_all = services.names_phrase([p for p in people if p.id != user.id])
    who_all_hi = services.names_phrase([p for p in people if p.id != user.id], hindi=True)
    notes_en, notes_hi, warnings = [], [], []
    if review.get("off_day"):
        notes_en.append(f"{day_en[:1].upper() + day_en[1:]} is a weekly off for someone in it.")
        notes_hi.append(f"{day_hi} किसी की छुट्टी का दिन है।")
        warnings.append(f"{day_en} is a weekly off for someone")
    question_en = question_hi = ""
    busy_en, busy_hi, hard = [], [], False
    seen = set()
    for c in clashes:
        p = c["person"]
        if p.id in seen:
            continue
        seen.add(p.id)
        if p.id == user.id:
            busy_en.append(f"you have {c['title']}")
            busy_hi.append(f"आपकी {c['title']} है")
            hard = hard or not c.get("routine")
        elif not _may_know(user, p, c):
            # The MD (to anyone else), and anyone's private item or routine: only that they are busy, never with what.
            busy_en.append(f"{sir if p.is_md else p.spoken_name} is busy")
            busy_hi.append(f"{sir_hi if p.is_md else p.spoken_name} बिज़ी हैं")
        else:
            busy_en.append(f"{p.spoken_name} has {c['title']}")
            busy_hi.append(f"{p.spoken_name} की {c['title']} है")
        what = c["title"] if _may_know(user, p, c) else "busy"
        warnings.append(f"{'You' if p.id == user.id else (sir if p.is_md else p.spoken_name)}: {what} ({tu.fmt_time(c['start'])}–{tu.fmt_time(c['end'])})")
    if busy_en:
        head_en = f"{address}, {item} with {who_all} {when_en}: " + "; ".join(busy_en) + " then."
        head_hi = f"{address_hi}, {when_hi} {who_all_hi} के साथ {item}: उस समय " + "; ".join(busy_hi) + "।"
        tail_en = f" Shall I put it at {alt_en}, when all of you are free?" if sug else " Shall I save it anyway?"
        tail_hi = f" {alt_hi} रख दूँ, जब सब फ्री हैं?" if sug else " फिर भी सेव कर दूँ?"
        question_en, question_hi = _insert_notes(head_en + tail_en, notes_en), _insert_notes(head_hi + tail_hi, notes_hi, hindi=True)
    elif review.get("needs_slot") and sug:
        s_en, e_en = tu.fmt_time(sug["start"]), tu.fmt_time(sug["end"])
        s_hi, e_hi = tu.fmt_time_hi(sug["start"]), tu.fmt_time_hi(sug["end"])
        s_day = tu.to_local(sug["start"]).date()
        if d:
            question_en = f"{address}, {item} with {who_all} {day_en}: all of you are free {s_en}–{e_en}. Shall I put it at {s_en}?"
            question_hi = f"{address_hi}, {day_hi} आप सब {s_hi} से {e_hi} तक फ्री हैं। {s_hi} रख दूँ?"
        else:
            question_en = f"{address}, {item} with {who_all}: all of you are free {tu.fmt_day(s_day)} {s_en}–{e_en}. Shall I put it then?"
            question_hi = f"{address_hi}, {tu.fmt_day_hi(s_day)} आप सब {s_hi} से {e_hi} तक फ्री हैं। तब रख दूँ?"
        question_en, question_hi = _insert_notes(question_en, notes_en), _insert_notes(question_hi, notes_hi, hindi=True)
    draft["schedule"] = {
        "for": "group", "asked": asked, "question": question_en, "question_hi": question_hi, "notes": notes_en, "notes_hi": notes_hi,
        "clashes": [{"title": c["title"] if _may_know(user, c["person"], c) else "", "start": c["start"].isoformat(),
                     "end": c["end"].isoformat(), "label": f"{tu.fmt_time(c['start'])}–{tu.fmt_time(c['end'])}",
                     "who": "You" if c["person"].id == user.id else c["person"].spoken_name} for c in clashes[:4]],
        "suggested": ({"due_date": sug["due_date"], "due_time": sug["due_time"], "label": alt_en} if sug else None),
        "options": {}, "hard": hard, "load": None, "off_day": bool(review.get("off_day")), "base_reply": draft.get("spoken_reply", ""),
    }
    draft["warnings"] = list(draft.get("warnings") or []) + warnings
    if question_en:
        draft["spoken_reply"] = question_en
    elif notes_en and draft.get("spoken_reply"):
        draft["spoken_reply"] = _insert_notes(draft["spoken_reply"], notes_en)


_FILLER_WORDS = {"meeting", "meet", "call", "with", "ke", "saath", "sath", "ki", "ka", "ko", "se", "wali", "wala", "the", "a", "an", "of",
                 "for", "and", "aur", "ji", "sir", "sahab", "visit", "discussion", "review", "about", "re", "on"}


def _distinctive(title: str) -> str:
    """The words that tell one item from another: "Meeting with Akash" -> "akash", so it is never a twin of
    "Meeting with Aman" just because both are meetings."""
    words = [w for w in re.findall(r"\w+", (title or "").lower()) if w not in _FILLER_WORDS]
    return " ".join(words)


def _similar_item(user: User, title: str, day: date, skip_ids=(), kinds=None) -> str:
    """The title of an open item on that day that looks like the same thing ("Meeting with Sharma ji" twice)."""
    want = _distinctive(title)
    if len(want) < 3:
        return ""
    for item in scheduling.commitments(user, day) + scheduling.dated_items(user, day):
        if item.get("id") in skip_ids or (kinds and item.get("kind") not in kinds):
            continue
        have = _distinctive(item["title"])
        if have and difflib.SequenceMatcher(None, want, have).ratio() >= 0.8:
            return item["title"]
    return ""


def _already_there(action: str, user: User, title: str, when: datetime | None) -> bool:
    """An open item with the same name at the same moment, whenever it was made (a personal entry and an official
    one): the same meeting is never in a diary twice. The diary looked at is the one the item goes into: the
    speaker's own, or the MD's for work sent to the MD; a meeting set with someone else is their own matter."""
    owner = user if action in {"private_task", "own_task", "pa_self_task"} else services.get_md() if action == "md_request" else None
    if owner is None or when is None or not title:
        return False
    want = " ".join((title or "").lower().split())
    for item in scheduling.commitments(owner, tu.to_local(when).date()):
        if item.get("private") and owner.id != user.id:
            continue  # someone else's personal item: "already there" would confirm a guess at its name
        if " ".join((item.get("title") or "").lower().split()) == want and abs((item["start"] - when).total_seconds()) <= 120:
            return True
    return False


def _person_label(name: str) -> str:
    name = " ".join((name or "").split())
    return name.title() if name == name.lower() else name


# Work or a message FOR SOMEONE ELSE: the names inside the instruction are that person's business ("Nikki ko bolo
# Aman ko bole mujhe call kare" — Nikki knows Aman). JARVIS never questions them; the item is saved as said.
_FOR_SOMEONE_ELSE = {"delegation", "team_delegation", "person_task", "person_meeting", "message", "md_request",
                     "pa_task", "pa_meeting", "mg_task"}


def _check_people(user: User, cmd: dict, draft: dict, address: str, history: list | None) -> None:
    """The people an item is WITH or ABOUT never stop it from being saved. What the speaker explains about a person
    ("Aman hamara vendor hai") is remembered as a contact at once. For the speaker's own item, a name JARVIS does not
    know for them yet is mentioned softly after the save ("I don't know Aman yet; tell me who that is when you have a
    moment") — asked once, never as a gate; if they carry on without answering, the name is kept as an outside
    contact so it is not asked again. For an item given to someone else nothing is asked at all."""
    saved = []
    for c in _contacts_of(cmd):
        try:
            services.add_contact(user, c["name"], c["note"])
            saved.append(_person_label(c["name"]))
        except services.ServiceError:
            pass
    # The person doing the work (or getting the message) is resolved by its own step, which asks its own "which
    # Rahul?" question; the people it is WITH or ABOUT are looked at here.
    doers = {services.norm_person(n) for n in _recipients_of(cmd)} if draft["action"] in _FOR_SOMEONE_ELSE else set()
    doers |= {services.norm_person(a.get("name") or "") for a in (draft.get("assignees") or []) if isinstance(a, dict)}
    names: list[str] = []
    for n in (cmd.get("people") or [])[:4]:
        if isinstance(n, str) and n.strip() and n.strip().lower() not in {x.lower() for x in names} \
                and services.norm_person(n) not in doers:
            names.append(n.strip())
    draft["people"] = names
    draft["contacts_saved"] = saved
    draft["unknown_people"] = []
    if draft["action"] in _FOR_SOMEONE_ELSE:
        if saved:
            draft["warnings"] = list(draft.get("warnings") or []) + [f"Saved as a contact: {', '.join(saved)}"]
        return
    last_jarvis = " ".join(str(t.get("text", "")) for t in (history or [])[-3:] if t.get("role") == "jarvis").lower()
    for name in names:
        label = _person_label(name)
        found = services.resolve_person(user, name)
        if found["status"] in ("known", "ambiguous"):
            continue  # two contacts with one name change nothing about what is saved
        if f"don't know {label}".lower() in last_jarvis or f"{label} को मैं अभी नहीं जानता".lower() in last_jarvis:
            # Mentioned last time and the speaker carried on: an outside contact from now on, not asked again.
            try:
                services.add_contact(user, label, "")
                saved.append(label)
            except services.ServiceError:
                pass
            continue
        draft["unknown_people"].append({"name": label, "suggestion": found["suggestions"][0] if found["suggestions"] else ""})
    if saved:
        draft["warnings"] = list(draft.get("warnings") or []) + [f"Saved as a contact: {', '.join(saved)}"]


def _save_contacts(user: User, cmd: dict, draft: dict) -> list[str]:
    """"Aman hamara vendor hai" said on its own (an answer to the soft word, or just mentioned): remembered now."""
    saved = []
    for c in _contacts_of(cmd):
        try:
            services.add_contact(user, c["name"], c["note"])
            saved.append(_person_label(c["name"]))
        except services.ServiceError:
            pass
    if saved:
        draft["contacts_saved"] = saved
        draft["warnings"] = list(draft.get("warnings") or []) + [f"Saved as a contact: {', '.join(saved)}"]
        if not draft.get("spoken_reply") or draft["action"] in ("unknown", "answer") and not draft.get("needs_clarification"):
            names = ", ".join(saved)
            draft["spoken_reply"] = f"Noted: {names}."
            draft["reply_en"], draft["reply_hi"] = draft["spoken_reply"], f"नोट कर लिया: {names}।"
    return saved


def _mention_unknown_people(draft: dict) -> None:
    """After a save: the soft word about a person JARVIS does not know yet, in the reply's language."""
    unknown = draft.get("unknown_people") or []
    if not unknown or draft["needs_clarification"] or not draft.get("spoken_reply"):
        return
    if not (draft.get("booked") or draft["action"] in SAVE_ACTIONS):
        return
    names = ", ".join(u["name"] for u in unknown)
    hint = next((u["suggestion"] for u in unknown if u["suggestion"]), "")
    en = f" I don't know {names} yet; tell me who that is when you have a moment." + (f" Or did you mean {hint}?" if hint else "")
    hi = f" {names} को मैं अभी नहीं जानता; जब समय हो, बता दीजिए कौन हैं।" + (f" या आपका मतलब {hint} था?" if hint else "")
    draft["spoken_reply"] = draft["spoken_reply"].rstrip() + en
    draft["speak_text"] = (draft.get("speak_text") or "").rstrip() + (hi if draft.get("speak_lang") == "hi" else en)
    draft["warnings"] = list(draft.get("warnings") or []) + [f"Not known yet: {names}"]


def _rebuilt(pending: dict, new: dict) -> dict:
    """The waiting card with a new day / time, ready to be looked at again."""
    trial = {k: v for k, v in pending.items()}
    if trial.get("action") == "change_task":
        trial["changes"] = {**(trial.get("changes") or {}), **new}
    else:
        trial.update(new)
        trial["due_label"] = _due_label(trial.get("due_date", ""), trial.get("due_time", ""))
    trial.update({"needs_clarification": False, "question": "", "question_hi": "", "schedule": None, "warnings": [],
                  "overrides": {}, "done_reply": "", "done_speak": "", "done_lang": "en"})
    return trial


def _confirm_with_pending(user: User, cmd: dict, pending: dict | None, address: str, draft: dict, text: str = "") -> dict:
    """A yes while a card waits. A plain yes takes the slot JARVIS offered (if it offered one); a time in the reply
    replaces the card's; keep_original saves it exactly as first said. Returns the draft to send back, which is a
    fresh question when the new time collides as well (asked at most twice). text: his words, read for which meeting
    he means and what to do with it when the card is a clash of his own."""
    draft["overrides"] = {}
    if not pending:
        return draft
    sched = pending.get("schedule") or {}
    if _hard_question(pending):
        # His own meeting or call over another: settled here, in his words (see _clash_way), and done at once.
        return _settle_clash(user, cmd, str(text or ""), pending, sched, address, draft)
    # "Keep this one here AND move the other" is a choice (push), not "save it as it is": the choice is read first.
    picked = str(cmd.get("setting_value") or "").strip().lower()
    has_options = isinstance(sched.get("options"), dict) and bool(sched.get("options"))
    def ask_again(lead_en: str = "", lead_hi: str = "") -> dict:
        again = dict(pending)
        lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
        q_en, q_hi = (lead_en + str(sched.get("question") or "")).strip(), (lead_hi + str(sched.get("question_hi") or "")).strip()
        again.update({"needs_clarification": False, "spoken_reply": q_en, "overrides": {}})
        again["speak_text"], again["speak_lang"] = (q_hi, "hi") if lang == "hi" and q_hi else (q_en, "en")
        return again

    if cmd.get("keep_original") and not (has_options and picked in {"fit", "push"}):
        if sched.get("hard") and sched.get("question"):
            # "Keep it there anyway" over another meeting: two meetings are never put at one time.
            return ask_again("Two meetings cannot be at the same time. ", "दो मीटिंग एक ही समय पर नहीं हो सकतीं। ")
        return draft
    d, t = _safe_date(str(cmd.get("due_date") or "")), _safe_time(str(cmd.get("due_time") or ""))
    offered = sched.get("suggested") or {}
    options = sched.get("options") if isinstance(sched.get("options"), dict) else {}
    choice = str(cmd.get("setting_value") or "").strip().lower()
    if options and not d and not t:
        if choice == "fit" and isinstance(options.get("fit"), dict):
            mins = options["fit"].get("duration_minutes")
            if isinstance(mins, int) and 5 <= mins <= 1440:
                draft["overrides"] = {"duration_minutes": mins}
                return draft
        if choice == "push" and isinstance(options.get("push"), list) and pending.get("action") in _BOOKABLE:
            # "Keep this one, move the others": the new meeting is saved where he said, every one in its way moves on
            # in turn, and he hears the day as it now stands. Done here, so the phone and the closed-app voice agree.
            _book_and_push(user, draft, pending, options["push"], address)
            draft["card_done"] = True  # the waiting card is settled: the phone closes it
            return draft
        if choice != "move":
            # A bare "yes" does not say which: ask again, shortly, rather than move anything on a guess.
            return ask_again()
    if not options and choice in {"fit", "push"} and not d and not t and sched.get("question"):
        # He asked for a way out that is not possible here (nothing can be pushed, there is no gap): say so and ask
        # again. The offered time is never taken unless he takes it.
        return ask_again("That is not possible here. ", "यहाँ ऐसा नहीं हो सकता। ")
    if not d and not t:
        if _safe_date(str(offered.get("due_date") or "")) and _safe_time(str(offered.get("due_time") or "")):
            draft["overrides"] = {"due_date": offered["due_date"], "due_time": offered["due_time"]}
        return draft
    is_change = pending.get("action") in ("change_task", "arrange_request")
    base = (pending.get("changes") or {}) if is_change else pending
    cur_date = _safe_date(str(base.get("due_date") or "")) or _safe_date(str(offered.get("due_date") or "")) \
        or tu.today_local().isoformat()
    cur_time = _safe_time(str(base.get("due_time") or ""))
    new = {"due_date": d or cur_date}
    if t or cur_time:
        new["due_time"] = t or cur_time
    draft["overrides"] = new
    asked = int(sched.get("asked") or 0)
    if new.get("due_time") and pending.get("action") in _SLOT_ACTIONS:
        trial = _rebuilt(pending, new)
        _advise_schedule(user, trial, address, asked=asked + 1)
        t_sched = trial.get("schedule") or {}
        if t_sched.get("clashes") and t_sched.get("question") and (asked < MAX_SCHEDULE_QUESTIONS or t_sched.get("hard")):
            lang = pending.get("reply_language") if pending.get("reply_language") in {"en", "hi"} else "en"
            trial["reply_language"] = lang
            hi = trial["schedule"]["question_hi"]
            trial["speak_text"], trial["speak_lang"] = (hi, "hi") if lang == "hi" and hi else (trial["spoken_reply"], "en")
            return trial
    return draft


_SCREEN_ACTIONS = {"export_pdf", "export_csv", "share", "send_list", "open_walkie", "open_item", "open_settings", "go_home"}


def _send_list(user: User, cmd: dict, draft: dict, on_screen: dict, include_private: bool, address: str, address_hi: str) -> None:
    """The card on screen as a message to the people named (a group by team_name)."""
    names = _recipients_of(cmd)
    people: list = []
    if names:
        for raw in names:
            found = services.find_people(raw, exclude=user)
            if found["status"] in ("known", "close"):
                people += found["people"]
            elif found["status"] == "ambiguous":
                _ask(draft, f"{address}, which {raw}: {' or '.join(found['options'])}?")
                return
            else:
                group, _label = services.find_group(raw, exclude=user)
                people += group
    if not people and cmd.get("team_name"):
        people, _label = services.find_group(str(cmd["team_name"]), exclude=user)
    if not people:
        _ask(draft, f"{address}, who should get this list?", f"{address_hi}, ये लिस्ट किसे भेजूँ?")
        return
    filters = on_screen.get("filters") or {}
    kind = str(filters.get("kind") or on_screen.get("kind") or "tasks")
    view = datacards.build(user, kind, include_private, params=filters) if kind in datacards.VIEW_KINDS else None
    text = (view or {}).get("text") or "\n".join(f"• {i['title']}" for i in on_screen.get("items", []))
    text = f"{on_screen.get('title') or (view or {}).get('title') or 'List'}\n{text}" if not text.startswith(on_screen.get("title") or "\0") else text
    if any(r.get("private") for r in (view or {}).get("rows") or []):
        _ask(draft, f"{address}, that list has your personal items in it; I won't send those. Ask for the official list and I'll send that.",
             f"{address_hi}, उस लिस्ट में आपके पर्सनल काम हैं; वो नहीं भेजूँगा। ऑफ़िशियल लिस्ट माँगिए, वो भेज दूँगा।")
        return
    try:
        services.send_message_to(user, people, text[:services.MESSAGE_MAX_CHARS])
    except services.ServiceError as err:
        _ask(draft, f"{address}, {err.message}")
        return
    who, who_hi = services.names_phrase(people), services.names_phrase(people, hindi=True)
    draft["booked"] = True
    _say(draft, f"Sent the list to {who}, {address}.", f"{who_hi} को लिस्ट भेज दी, {address_hi}।")


def _clean_screen(screen) -> dict | None:
    """What the app says is on its screen (a data card): untrusted, so only short plain fields are kept. The
    card's filters (the request it was built from) come along, so the next question can narrow the same list."""
    if not isinstance(screen, dict):
        return None
    items = []
    for it in (screen.get("items") if isinstance(screen.get("items"), list) else [])[:15]:
        if isinstance(it, dict) and it.get("id") and it.get("title"):
            items.append({"id": str(it["id"])[:64], "title": str(it["title"])[:120]})
    kind = str(screen.get("kind") or "")[:20]
    if not kind:
        return None
    out = {"kind": kind, "title": str(screen.get("title") or "")[:80], "items": items}
    filters = screen.get("filters")
    if isinstance(filters, dict):
        from . import listviews
        req_kind = str(filters.get("kind") or kind)[:20]
        out["filters"] = listviews.request_of(req_kind if req_kind in datacards.VIEW_KINDS else kind, listviews.clean_params(filters))
    return out


def build_draft(user: User, text: str, previous: str = "", history: list | None = None,
                awaiting: str = "", choices: dict | None = None, include_private: bool = True,
                pending: dict | None = None, screen: dict | None = None, cmd: dict | None = None,
                engine_only: bool = False, asked: dict | None = None, utterance: str = "", lanes: bool = True) -> dict:
    """awaiting: short description of a draft JARVIS has just read back and is waiting to have confirmed.
    choices: {"intent": ..., "items": [{"id", "title"}]} when JARVIS just asked "which one?" — the text is the answer.
    include_private=False: phone locked; the MD's private items are kept out of the model's view.
    pending: the waiting card itself (so a yes can take the time JARVIS offered, or a new time can be checked).
    cmd: the command already read (the live voice line fills the form itself, core/livevoice.py): no model is
    asked; everything after the reading runs exactly as it does for a sentence the brain read.
    engine_only: the fixed engine reads it even when the act path is on (the act path hands over what it has no tool for).
    asked: what JARVIS just asked and is waiting on (a count of what came, a reminder's question, the card), as
    plain facts: the act path reads the words as its answer with the thread in front of it (27 Nov 2026)."""
    # The act path (core/act.py, 25 Nov 2026): a sentence with no card waiting on the phone is read and done by the
    # model with the day's thread, and so is the answer to what JARVIS asked when the phone says what that was
    # (`asked`); this engine reads it only when the model cannot be reached (or a card is open and nothing says so).
    from . import act, hinglish  # noqa: PLC0415
    from . import lanes as lanes_mod  # noqa: PLC0415 — act and the lanes build on this module
    # His phone's spellings read as the words they are before anything reads the sentence (10 Dec 2026: "meri cal kitni
    # meeting hai" — the recogniser's "cal" for कल — reached the brain as is, was read as the calendar, and today was
    # answered for tomorrow; the day reading never saw a day word). Lanes, reader, brain and day reading all get it.
    text = hinglish.normalise(text or "")
    from . import suggest  # noqa: PLC0415 — suggest builds on this module's neighbours
    # The end of every answer (12 Dec 2026, his ask): after a work answer, one suggestion ending in a question a yes
    # carries out (core/suggest.py). The moment this sentence began, so a question it opened itself is known.
    since = timezone.now()
    if cmd is None and not engine_only:
        suggest.HANDED.set([])
    plain = (lanes and getattr(settings, "JARVIS_LANES", True) and cmd is None and not engine_only and (text or "").strip()
             and not awaiting and not (choices or {}).get("items") and not asked and not pending)
    if plain:
        from . import reader  # noqa: PLC0415 — reader builds on the lanes
        if reader.enabled():
            # Understanding first (11 Dec 2026, his rule: "you have to understand the intent"): only the words that cannot
            # mean two things are answered before the model reads the sentence (the clock, undo, bas, a yes or no to an
            # open clash or offer). The reader then reads what is wanted and whose it is, and code answers exactly that or
            # does it; whatever is not an exact fit goes on to the full brain below. No pattern decides what he meant.
            fast = lanes_mod.control(user, text, include_private)
            if fast is not None:
                return fast
            fast = reader.read(user, text, include_private)
            if fast is not None:
                return suggest.after(user, fast, include_private, since)
        else:
            # No reader (the GPT brain): the shapes of 8 Dec as before, the model for anything they do not take.
            fast = lanes_mod.try_lanes(user, text, include_private)
            if fast is not None:
                return suggest.after(user, fast, include_private, since)
    if cmd is None and not engine_only and act.enabled() and (asked or (not awaiting and not (choices or {}).get("items"))):
        done = act.run(user, text, previous=previous, history=history, include_private=include_private, screen=screen,
                       asked=asked, pending=pending if asked else None, utterance=utterance)
        if done is not None:
            return done if asked else suggest.after(user, done, include_private, since)
    full_text = f"{previous}. {text}".strip(". ") if previous else text
    if (choices or awaiting) and _FRESH_QUESTION.search(text) and not _POINTING.search(text) and _ordinal_index(text) is None \
            and not re.search(r"\bwal[ai]\b|वाल[ाी]", text, re.IGNORECASE) and not hinglish_parser.yes_no(text):
        # A fresh question while JARVIS waits on him ("meri aaj kitni meeting hai?" right after "which one?") is
        # answered on its own; the waiting question is left behind, never glued to the answer (25 Nov 2026).
        choices, awaiting, pending, previous = None, "", None, ""
        full_text = text
    card = _clean_pending(pending) if awaiting else None  # the waiting card (not to be confused with pending requests)
    ctx = services.ai_context(user, include_private=include_private)
    # The language to answer in, from the sentence itself (or lately); the model is told, not asked.
    ctx["reply_language"] = lang_mod.lang_for(user, text)
    # The last few turns of THIS conversation, so follow-ups like "aur Neha ko bhi" make sense.
    ctx["conversation"] = ai_brain.history_text(history)
    # The card he is looking at, so "is list ka PDF", "pehla wala" or a bare name from the list make sense.
    on_screen = _clean_screen(screen)
    if on_screen:
        ctx["on_screen"] = on_screen
    # The list JARVIS answered with last (its filters), so "sirf meetings" / "aur Sir ke diye hue" / "sab dikhao"
    # start from the same list even when the phone sent no card.
    last = services.last_view(user, include_private=include_private)
    if last and not (on_screen or {}).get("filters"):
        ctx["last_list"] = last
    # What JARVIS saved or sent a moment ago (so "undo" / "wapas lo" / "mat bhejo" can take it back).
    from . import actions  # noqa: PLC0415 — actions imports this module
    done = actions.last_done(user)
    if done:
        ctx["just_saved"] = done.get("label") or "the last instruction"
    model_text = full_text
    if choices and choices.get("items"):
        ctx["choices"] = {"intent": choices["intent"], "items": [{"id": i["id"], "title": i["title"]} for i in choices["items"][:10]]}
        model_text = text  # the answer on its own; the choices carry the question
    if awaiting:
        # The reply goes to the model on its own (so a side question is not glued onto the draft);
        # the draft and its original sentence are background.
        ctx["awaiting_confirmation"] = {"draft": awaiting[:400], "original_sentence": previous[:1000]}
        sched = (card or {}).get("schedule") or {}
        if sched.get("question"):
            base = card.get("changes") if card.get("action") == "change_task" else card
            ctx["awaiting_confirmation"]["jarvis_asked"] = str(sched["question"])[:300]
            ctx["awaiting_confirmation"]["original_time"] = {"due_date": base.get("due_date", ""), "due_time": base.get("due_time", "")}
            if sched.get("suggested"):
                ctx["awaiting_confirmation"]["offered_time"] = {"due_date": sched["suggested"].get("due_date", ""),
                                                                "due_time": sched["suggested"].get("due_time", "")}
        model_text = text
    staff_names = [s["name"] for s in ctx["staff"]]
    pending = ctx.get("pending_requests", [])
    if cmd is not None:
        cmd = {**cmd, "engine": "ai", "ai_failed": False}
    else:
        cmd = ai_brain.interpret(model_text, ctx, staff_names, has_pending_requests=bool(pending), user=user)
    ai_failed = bool(cmd.get("ai_failed"))
    if awaiting and cmd.get("engine") == "rules" and not ai_failed and not hinglish_parser.yes_no(text):
        # Offline parser has no context: re-read the change together with the original sentence.
        cmd = ai_brain.interpret(full_text, ctx, staff_names, has_pending_requests=bool(pending), user=user)
    if awaiting and cmd.get("engine") == "rules":
        # Offline: only a plain short yes / no is understood; anything else is treated as a change.
        answer = hinglish_parser.yes_no(text)
        if answer:
            cmd["intent"] = "confirm_pending" if answer == "yes" else "cancel_pending"
    if ai_failed and cmd.get("intent") not in {"confirm_pending", "cancel_pending"}:
        # The AI is switched on but could not be reached: a rough reading must never become a task, a title or an
        # answer. JARVIS says it did not get that, and nothing is saved.
        cmd = {**cmd, "intent": "unknown", "title": "", "spoken_reply": "", "spoken_reply_hi": "", "needs_clarification": False,
               "clarification_question": "", "more_items": [], "kind": "TASK"}
    if cmd.get("intent") in {"confirm_pending", "cancel_pending"} and not awaiting:
        if cmd["intent"] == "cancel_pending" and choices and choices.get("items"):
            cmd["_drop_choices"] = True  # "nahi" / "rehne do" to "which one?": the question is withdrawn, nothing is touched
        else:
            cmd["intent"] = "unknown"  # nothing is waiting to be confirmed
    if choices and choices.get("items") and cmd.get("target_refs") and cmd.get("intent") in {"unknown", "query", "small_talk"}:
        cmd["intent"] = choices["intent"]  # the model picked items but forgot to carry the pending intent
    if choices and choices.get("items") and not cmd.get("target_refs") and _ALL_OF_THEM.search(text) and len(text.split()) <= 5 \
            and cmd.get("intent") in {"unknown", "query", "small_talk", "cancel_pending", "confirm_pending", choices["intent"]}:
        # "Dono delete kar do" / "both" / "sab" as the SHORT answer to "which one?": every one offered, whatever the
        # model made of it. A longer sentence that happens to contain "sab" is its own instruction.
        cmd["target_refs"] = [i["id"] for i in choices["items"]]
        cmd["intent"] = choices["intent"]
    if choices and choices.get("items") and not cmd.get("target_refs") and not cmd.get("more_items") \
            and cmd.get("intent") in {"unknown", "query", "small_talk", "confirm_pending", "cancel_pending", choices["intent"]}:
        # The answer to "which one?" read by the server as well: "doosra" / "the first one" by its place among the
        # choices, or the words of one title ("Pune wala"), so the same question is never asked again once answered.
        picked = _pick_choice(text, choices["items"], by_words=cmd.get("intent") not in {"confirm_pending", "cancel_pending"})
        if not picked:
            picked = _pick_by_when(text, user, choices["items"])  # "kal wali", "4 baje wali", "Friday wali"
        if picked:
            cmd["target_refs"] = [i["id"] for i in picked]
            cmd["intent"] = choices["intent"]

    # While a draft waits, a change keeps the original sentence (it becomes the task description);
    # a side question or a brand-new topic stands on its own. A new item said while his own clash question is open
    # (several things in one breath: the live line brings them one by one) is its own sentence too.
    beside = card if _hard_question(card) and cmd.get("intent") in _TASK_INTENTS | {"send_alert"} and not cmd.get("more_items") else None
    if beside is not None and _same_thing(str(cmd.get("title") or ""), str(card.get("title") or "")):
        # "Khanna ji ko 2:30 rakho" heard as a new meeting with Khanna while Khanna's clash question is open: it is
        # the answer (a time for the one waiting), not a second meeting.
        cmd = {**cmd, "intent": "confirm_pending", "keep_original": False, "setting_value": "", "more_items": []}
        beside = None
    if awaiting and (cmd.get("intent") not in _TASK_INTENTS or beside):
        full_text = text
    address = services.address_of(user)
    address_hi = services.address_hi_of(user)
    intent = _route_intent(user, cmd, full_text)
    # Which language JARVIS answers in: a pinned setting, else this sentence, else the model's reading, else lately.
    heard = lang_mod.detect(text) or lang_mod.clean(cmd.get("reply_language"))
    reply_language = lang_mod.lang_for(user, text, cmd.get("reply_language"))
    lang_mod.remember(user, heard)

    draft = _draft_for(user, cmd, intent, full_text, reply_language, ctx, on_screen, card, history, include_private, pending)
    if draft.pop("_reinterpret", False):
        # The answer model said this is an instruction, not a question (25 Nov 2026): the brain reads the words
        # itself and everything runs as for a sentence it read; a reading that is still a question keeps the answer.
        fresh = ai_brain.interpret(full_text, ctx, staff_names, has_pending_requests=bool(pending), user=user)
        if not fresh.get("ai_failed") and fresh.get("intent") not in {"query", "unknown", "small_talk", "confirm_pending", "cancel_pending"}:
            return build_draft(user, text, previous, history, awaiting, choices, include_private, card, screen,
                               cmd={**fresh, "_reasked": True})

    # More than one thing in one breath ("4 baje Aman ke saath meeting aur 8 baje Sharma ji ke saath"): every further
    # item is built by exactly the same rules (where it goes, is the person known, does it clash) and rides along on
    # the same card, so one yes saves them all and nothing is dropped.
    extras = [it for it in (cmd.get("more_items") or [])[:MAX_ITEMS - 1] if isinstance(it, dict)]
    if extras and (draft["action"] in SAVE_ACTIONS | {"choose_destination"} or draft.get("reminder_saved")):
        subs = []
        for it in extras:
            sub_cmd = {**_EMPTY_ITEM, **{k: v for k, v in it.items() if k in _ITEM_KEYS}, "_sub": True, "engine": cmd.get("engine", "rules"),
                       "reply_language": reply_language}
            sub_intent = _route_intent(user, sub_cmd, full_text)
            if sub_intent not in _TASK_INTENTS | {"pa_own", "send_alert"}:  # "pa_own" = a team member's own (routed, never the model's word)
                continue
            sub = _draft_for(user, sub_cmd, sub_intent, full_text, reply_language, ctx, on_screen, None, history, include_private, pending)
            if sub["action"] in SAVE_ACTIONS | {"choose_destination"}:
                subs.append(sub)
        if subs and draft.get("reminder_saved"):
            # The reminder is already set; the rest becomes the card.
            draft, subs = subs[0], subs[1:]
        slim = [{k: v for k, v in sub.items() if k not in {"categories", "staff_candidates", "target_candidates", "view"}} for sub in subs]
        if slim and draft["action"] in SAVE_ACTIONS | {"choose_destination"}:
            _combine_batch(draft, slim, address, address_hi, reply_language)
    names = [_quiet_label(it) for it in [draft] + [b for b in (draft.get("batch") or []) if isinstance(b, dict)]] if beside else []
    _auto_save(user, draft, cmd, full_text)
    if beside is not None:
        return _beside_waiting_card(draft, beside, names)
    return draft


def _beside_waiting_card(draft: dict, card: dict, names: list[str]) -> dict:
    """A new item came in while his clash question is still open (the live voice brings the things of one breath one
    by one, and the phone keeps the card). The question is not asked twice and nothing is read out in between: a clear
    item is saved quietly and named once the card is settled; one that itself needs a word (another clash, a name
    nobody knows) waits its turn in line behind the card. The card goes back as it is, with nothing to say."""
    saved = bool(draft.get("undo") or draft.get("reminder_saved") or draft.get("saved_count"))
    out = dict(card)
    out["quiet"], out["queue"] = list(card.get("quiet") or []), list(card.get("queue") or [])
    if draft.get("booked") or draft.get("reminder_saved"):
        if saved:
            out["quiet"] += names
            out["saved_now"] = True
    elif draft.get("action") in SAVE_ACTIONS | {"choose_destination"}:
        out["queue"].append({k: v for k, v in draft.items() if k not in {"categories", "staff_candidates", "target_candidates", "view"}})
    else:
        draft["keep_card"] = True  # something else came of it (an error, a side answer): said as it is; the card stays
        return draft
    out.update({"spoken_reply": "", "speak_text": "", "reply_en": "", "reply_hi": "", "done_reply": "", "done_speak": "",
                "booked": False, "card_done": False, "needs_clarification": False, "keep_card": True, "view": None})
    return out


MAX_ITEMS = 200  # a safety bound on one breath, never a rule: he says as many things as he likes at once (25 Nov 2026)


def _auto_save_ok(draft: dict) -> bool:
    """Is the card complete and clear enough to do at once, without "shall I save it?"? Every item must be for a
    known person (or the speaker), have its words, and nothing may be in question (no unknown name, no clash, no
    time already gone). A rough reading (the AI could not be reached) never saves by itself, except a message
    (which was always sent at once)."""
    items = [draft] + [b for b in (draft.get("batch") or []) if isinstance(b, dict)]
    if draft.get("needs_clarification") or draft.get("card_done") or draft.get("booked"):
        return False
    # Several things in one breath go at once too, when every one of them is clear (his rule, 28 Nov 2026: never
    # "bhej dun?"; the list shows on the phone while it goes). Until 28 Nov a list waited for his yes.
    for it in items:
        if it.get("action") not in AUTO_ACTIONS or it.get("needs_clarification"):
            return False
        sched = it.get("schedule") or {}
        if sched.get("question") or sched.get("hard") or sched.get("clashes"):
            return False
        if it["action"] == "message":
            if not (it.get("message") and it.get("assignees")):
                return False
        elif not (it.get("title") or "").strip():
            return False
        if it["action"] in {"person_task", "person_meeting"} and not it.get("assignees"):
            return False
    if all(it["action"] == "message" for it in items):
        return True
    return draft.get("engine") == "ai"


def _auto_save(user: User, draft: dict, cmd: dict, full_text: str) -> None:
    """"Sunil ko bolo kal tak bank ka kaam kar de": who, what and when are all there, so JARVIS does it and says
    what it did ("Done, Sir: given to Sunil for tomorrow."), with an undo for a minute, instead of asking. The same
    sentence heard twice is done once."""
    if cmd.get("_sub") or not _auto_save_ok(draft):
        return
    from . import actions  # noqa: PLC0415 — actions imports this module
    items = [draft] + [b for b in (draft.get("batch") or []) if isinstance(b, dict)]
    fresh = []
    for it in items:
        it = {**it, "transcript": it.get("transcript") or full_text}
        when = None
        if it.get("due_date") and it.get("due_time"):
            when = tu.combine_local(date.fromisoformat(it["due_date"]), time.fromisoformat(it["due_time"]))
        key = it.get("message") if it["action"] == "message" else it.get("title", "")
        who = it.get("assignees")
        if it["action"] == "arrange_request" and isinstance(it.get("about"), dict):
            who = list(who or []) + [{"about": it["about"].get("id")}]
        if _just_saved(user, it["action"], key, when, who):
            continue
        fresh.append(it)
    lang = draft.get("reply_language") if draft.get("reply_language") in {"en", "hi"} else "en"
    if not fresh:
        # The same sentence a second time within moments (the live line calling the form again, the phone retrying a
        # slow answer): it was done once, and nothing is said twice. Said again after a while: told it is already done.
        last = actions.last_done(user)
        try:
            echo = bool(last) and (timezone.now() - datetime.fromisoformat(str(last["at"]))).total_seconds() <= ECHO_SECONDS
        except (TypeError, ValueError):
            echo = False
        en, hi = ("", "") if echo else ("That's already done.", "ये पहले ही हो चुका है।")
        result = {"saved": 0, "failed": []}
    else:
        card = {**fresh[0], "batch": fresh[1:]}
        result = actions.run_card(user, card)
        en, hi = result["en"], result["hi"]
        # The model's own "done" line reads best for one simple item it fully understood (it names the person as
        # said); the server's line is used for lists, and whenever the model's line could be stale.
        done = (cmd.get("done_reply") or "").strip()
        if len(items) == 1 and result["saved"] == 1 and done and items[0]["action"] in {"private_task", "own_task"}:
            done_hi = (cmd.get("done_reply_hi") or "").strip()
            en, hi = done, done_hi if _DEVANAGARI.search(done_hi) else hi
    draft["action"], draft["booked"], draft["batch"] = "answer", True, []
    draft["needs_clarification"], draft["question"], draft["schedule"] = False, "", None
    draft["undo"] = bool(result.get("saved"))
    draft["saved_count"] = result.get("saved", 0)
    _say(draft, en, hi)
    draft["speak_text"], draft["speak_lang"] = (hi, "hi") if lang == "hi" and hi else (en, "en")
    draft["done_reply"] = draft["done_speak"] = ""


# The fields one further item may carry (everything else is the main command's business).
_ITEM_KEYS = {"intent", "title", "notes", "kind", "priority", "due_date", "due_time", "due_in_minutes", "duration_minutes",
              "remind_before_minutes", "staff_name", "team_name", "people", "reminder_line", "recipients", "personal"}
_EMPTY_ITEM = {"intent": "create_task", "title": "", "notes": "", "kind": "TASK", "priority": "NORMAL", "due_date": "", "due_time": "",
               "due_in_minutes": 0, "duration_minutes": 0, "remind_before_minutes": 0, "staff_name": "", "team_name": "", "people": [],
               "reminder_line": "", "needs_clarification": False, "clarification_question": "", "spoken_reply": "", "spoken_reply_hi": "",
               "done_reply": "", "done_reply_hi": "", "new_contacts": [], "category_key": "", "target_ref": "", "target_refs": [],
               "changed_fields": [], "keep_original": False, "recipients": [], "personal": False}


def _item_phrase(d: dict, sir_hi: str) -> tuple[str, str]:
    """One item of a list read back: "Personal meeting: Meeting with Aman, today at 4 PM" (and its Hindi twin)."""
    pa_name = d.get("pa_name") or "your PA"
    staff = (d.get("staff") or {}).get("name")
    kind_en = {"MEETING": "meeting", "CALL": "call", "PAYMENT": "payment", "FOLLOW_UP": "follow-up", "APPROVAL": "approval"}.get(d.get("kind"), "task")
    kind_hi = _KIND_HI.get(d.get("kind"), "टास्क")
    what = {"private_task": f"personal {kind_en}", "md_request": f"{kind_en} for {services.md_address()}",
            "arrange_request": f"ask {pa_name}",
            "delegation": f"{kind_en} for {staff}" if staff else "task for staff", "team_delegation": f"task for {(d.get('team') or {}).get('label') or 'the team'}",
            "pa_task": f"{kind_en} for {pa_name}", "pa_meeting": f"meeting with {pa_name}", "pa_self_task": f"your own {kind_en}",
            "person_task": f"{kind_en} for {pa_name}", "person_meeting": f"meeting with {pa_name}", "own_task": f"your own {kind_en}",
            "message": f"message to {pa_name}",
            "mg_task": f"{kind_en} for {d.get('mg_name') or 'the manager'}",
            "choose_destination": kind_en}.get(d.get("action"), kind_en)
    what_hi = {"private_task": f"पर्सनल {kind_hi}", "md_request": f"{sir_hi} के लिए {kind_hi}",
               "arrange_request": f"{pa_name} को कहना",
               "delegation": f"{staff} के लिए {kind_hi}" if staff else "स्टाफ़ के लिए टास्क", "team_delegation": "टीम के लिए टास्क",
               "pa_task": f"{pa_name} के लिए {kind_hi}", "pa_meeting": f"{pa_name} के साथ मीटिंग", "pa_self_task": f"आपका अपना {kind_hi}",
               "person_task": f"{pa_name} के लिए {kind_hi}", "person_meeting": f"{pa_name} के साथ मीटिंग", "own_task": f"आपका अपना {kind_hi}",
               "message": f"{pa_name} को संदेश",
               "mg_task": f"{d.get('mg_name') or 'मैनेजर'} के लिए {kind_hi}",
               "choose_destination": kind_hi}.get(d.get("action"), kind_hi)
    due_en = d.get("due_label") or ""
    due_hi = (f"{tu.minutes_phrase_hi(d['due_in_minutes'])} में" if d.get("due_in_minutes") else _due_label_hi(d.get("due_date", ""), d.get("due_time", "")))
    return (f"{what}: {d.get('title') or '(no title)'}" + (f", {due_en}" if due_en else ""),
            f"{what_hi}: {d.get('title') or '(बिना नाम)'}" + (f", {due_hi}" if due_hi else ""))


def _combine_batch(draft: dict, subs: list[dict], address: str, address_hi: str, reply_language: str) -> None:
    """The main card plus its further items become one card: one read-back, one yes. A question about any one of
    them is asked first (the rest wait on the same card); the items' warnings travel along, named."""
    draft["batch"] = subs
    sir_hi = services.md_address_hi()
    for s in subs:
        for w in s.get("warnings") or []:
            draft["warnings"].append(f"{s.get('title') or 'one item'}: {w}")
    if draft["needs_clarification"]:
        return  # the main item's own question comes first; the others ride along until it is answered
    asking = next((s for s in subs if s.get("needs_clarification") and s.get("question")), None)
    if asking:
        _ask(draft, asking["question"], asking.get("question_hi", ""))
        draft["spoken_reply"] = draft["question"]
        if reply_language == "hi" and draft["question_hi"]:
            draft["speak_text"], draft["speak_lang"] = draft["question_hi"], "hi"
        else:
            draft["speak_text"], draft["speak_lang"] = draft["question"], "en"
        return
    # One of the further items lands on a meeting already there (or has no time yet) while the main one is clear:
    # that one comes FIRST, as the card itself, with its own question (keep it short / move the other / put it
    # elsewhere), and the rest ride along to be saved with it. Before, such a clash in a further item was read out
    # as "N things, shall I save all?" and the yes saved it over the other meeting.
    clashing = next((s for s in subs if not (draft.get("schedule") or {}).get("question") and (s.get("schedule") or {}).get("question")), None)
    if clashing is not None:
        main = {k: v for k, v in draft.items() if k != "batch"}
        others = [s for s in subs if s is not clashing]
        draft.clear()
        draft.update(clashing)
        draft["batch"] = [main] + others
        draft["warnings"] = list(clashing.get("warnings") or []) + [f"{s.get('title') or 'one item'}: {w}" for s in [main] + others for w in (s.get("warnings") or [])]
        n = 1 + len(draft["batch"])
        q_en, q_hi = clashing.get("spoken_reply") or clashing["schedule"]["question"], clashing["schedule"].get("question_hi") or ""
        strip = lambda q, a: q[len(a) + 2:] if q.lower().startswith(a.lower() + ", ") else q  # noqa: E731
        en = f"{address}, {n} things; one first: {strip(q_en, address)}"
        hi = f"{address_hi}, {n} काम; पहले एक: {strip(q_hi, address_hi)}" if q_hi else ""
        _say(draft, en, hi)
        draft["speak_text"], draft["speak_lang"] = (hi, "hi") if reply_language == "hi" and hi else (en, "en")
        draft["done_reply"] = draft["done_speak"] = ""
        return
    items = [draft] + subs
    n = len(items)
    en_parts, hi_parts = zip(*(_item_phrase(d, sir_hi) for d in items))
    en = f"{address}, {n} things: " + "; ".join(en_parts) + f". Shall I save all {n}?"
    hi = f"{address_hi}, {n} काम: " + "; ".join(hi_parts) + f"। सभी {n} सेव कर दूँ?"
    _say(draft, en, hi)
    draft["speak_text"], draft["speak_lang"] = (hi, "hi") if reply_language == "hi" else (en, "en")
    draft["done_reply"] = draft["done_speak"] = ""  # the saved line is built from what was really saved


def _prepare_arrange(user: User, draft: dict, person: User, item: dict, address: str, address_hi: str) -> None:
    """Someone on the team is asked to move an item of the speaker's (usually a meeting) to a new time. The card
    names the meeting, its time now and the time asked for; it is done at once when nothing is in the way (the
    diary check still runs on the new time), and the meeting itself stays until the person confirms."""
    task = _target_task(item)
    changes = draft["changes"]
    draft["action"] = "arrange_request"
    draft["assignees"] = [_person_option(person)]
    draft["pa_name"] = person.spoken_name
    now_en = tu.due_phrase(task.due_kind, task.due_date, task.due_at) if task is not None else (item.get("due_label") or "")
    now_hi = tu.due_phrase_hi(task.due_kind, task.due_date, task.due_at) if task is not None else now_en
    new_date = changes.get("due_date") or (task.due_date.isoformat() if task is not None and task.due_date else "")
    new_time = changes.get("due_time") or (tu.to_local(task.due_at).strftime("%H:%M") if task is not None and task.due_at else "")
    new_en = _due_label(new_date, new_time) if new_date else describe_changes(changes)
    new_hi = _due_label_hi(new_date, new_time) if new_date else describe_changes_hi(changes)
    his, his_hi = "your", "आपकी"
    what = item.get("title") or "the meeting"
    # The task the person gets: what to move, from when, to when.
    draft["title"] = f"Move {what} to {new_en}" if new_en else f"Change {what}: {describe_changes(changes)}"
    draft["arrange"] = {"due_date": new_date, "due_time": new_time, **({"duration_minutes": changes["duration_minutes"]} if changes.get("duration_minutes") else {})}
    draft["about"] = {"scope": item.get("scope") or "shared", "id": item["id"], "title": what, "when": now_en}
    _say(draft, f"{address}, ask {person.spoken_name} to move {his} {what}" + (f" ({now_en})" if now_en else "") + f" to {new_en}?",
         f"{address_hi}, {person.spoken_name} को कहूँ कि {his_hi} {what}" + (f" ({now_hi})" if now_hi else "") + f" {new_hi} पर कर दे?")


def _hand_over(user: User, draft: dict, person: User, item: dict, address: str, address_hi: str) -> None:
    """"Ye Nikki ko de do": an existing work item goes to someone else at once (services.reassign_task: the one who had
    it and the giver are told, the new person is rung); a personal item cannot go anywhere."""
    draft["action"], draft["needs_clarification"], draft["question"] = "answer", False, ""
    task = _target_task(item)
    if task is None:
        _say(draft, f"{address}, I can't find that item any more.", f"{address_hi}, वो काम अब नहीं मिल रहा।")
        return
    if not isinstance(task, SharedTask):
        _say(draft, f"{address}, that is your personal item, so it cannot be given to {person.spoken_name}. Say 'Nikki ko bolo …' to give {person.spoken_name} a task of their own.",
             f"{address_hi}, ये आपका पर्सनल काम है, इसलिए {person.spoken_name} को नहीं दिया जा सकता। उन्हें अलग से टास्क देने के लिए बोलिए '{person.spoken_name} ko bolo …'।")
        return
    old = task.assignee_user
    try:
        task = services.reassign_task(user, task.id, person)
    except services.ServiceError as err:
        _say(draft, f"Sorry {address}, {err.message}", f"माफ़ कीजिए {address_hi}, {err.message}")
        return
    draft["booked"], draft["settled"] = True, {"ref_type": "shared_task", "ref_id": str(task.id)}
    told = old.spoken_name if old is not None and old.id != user.id and old.is_active else ""
    _say(draft, f"{task.title} is with {person.spoken_name} now." + (f" {told} has been told." if told else ""),
         f"{task.title} अब {person.spoken_name} के पास है।" + (f" {told} को बता दिया।" if told else ""))


def _steps_of(raw) -> list[str]:
    """The checklist of one task as the model gives it: "Hotel | Flights | Car" (the schema's form), or a list."""
    if isinstance(raw, str):
        raw = re.split(r"\s*[|;]\s*|\s*\n\s*", raw)
    return [str(s).strip()[:200] for s in (raw or []) if isinstance(s, str) and str(s).strip()][:40]


def _contacts_of(cmd: dict) -> list[dict]:
    """new_contacts as {"name", "note"}: the model writes "Name - who they are" (older readings: objects)."""
    out = []
    for c in (cmd.get("new_contacts") or [])[:3]:
        if isinstance(c, dict):
            name, note = str(c.get("name") or "").strip(), str(c.get("note") or "").strip()
        else:
            name, _, note = str(c or "").partition(" - ")
            if not _:
                name, _, note = str(c or "").partition(": ")
            name, note = name.strip(), note.strip()
        if name:
            out.append({"name": name, "note": note})
    return out


def _act_on_item(user: User, cmd: dict, intent: str, draft: dict, ctx: dict, on_screen: dict | None, full_text: str,
                 address: str, address_hi: str) -> None:
    """Done at once on one existing item (Nov 2026): an update on it (update_task: the other side hears it), a step of
    its checklist ticked (tick_step: the last one offers "mark it done?"), or an approval decided (approve_item)."""
    draft["action"], draft["needs_clarification"], draft["question"] = "answer", False, ""
    open_items = ctx["open_items"]["overdue"] + ctx["open_items"]["today"] + ctx["open_items"]["upcoming"]
    by_id = {i["id"]: i for i in open_items}
    for i in list((on_screen or {}).get("items", [])) + list(ctx.get("tasks_i_gave") or []):
        by_id.setdefault(i["id"], i)
    # An id the model (or the live form) names that is not in the lists above: any work item this person may see.
    for ref in [r for r in (cmd.get("target_refs") or []) if isinstance(r, str)] + [str(cmd.get("target_ref") or "")]:
        if ref and ref not in by_id and re.fullmatch(r"[0-9a-fA-F-]{36}", ref):
            found = services.visible_shared_qs(user).filter(id=ref).first()
            if found is not None:
                by_id[ref] = services.shared_item(found)
    chosen = _chosen(cmd, by_id)
    words = draft.get("title") or ""
    matches = chosen or _match_items(words or full_text, list(by_id.values()))
    if intent == "approve_item" and not chosen:
        approvals = [i for i in by_id.values() if i.get("kind") == Kind.APPROVAL]
        matches = [m for m in matches if m.get("kind") == Kind.APPROVAL] or (approvals if len(approvals) == 1 else approvals if not words else [])
    if intent == "tick_step" and not chosen:
        # The step's words name the item too ("hotel ho gaya" -> the item whose checklist has Hotel).
        with_steps = [i for i in by_id.values() if i.get("steps")]
        hits = [i for i in with_steps if any(set(re.findall(r"[a-z0-9]+", (words or full_text).lower())) & set(re.findall(r"[a-z0-9]+", str(s).lower()))
                                                 for s in i["steps"])]
        matches = hits or [m for m in matches if m.get("steps")]
    if len(matches) != 1:
        verb = {"update_task": "update", "tick_step": "tick", "approve_item": "decide"}[intent]
        verb_hi = {"update_task": "अपडेट करूँ", "tick_step": "टिक करूँ", "approve_item": "तय करूँ"}[intent]
        draft["target_candidates"] = matches[:5]
        if matches:
            names = _named(matches)
            _ask(draft, f"{address}, which one should I {verb}: {names}?", f"{address_hi}, कौन सा {verb_hi}: {names}?")
        else:
            _ask(draft, f"{address}, which item is that about?", f"{address_hi}, ये किस काम के बारे में है?")
        return
    item = matches[0]
    draft["target"], draft["targets"] = item, [item]
    task = _target_task(item)
    if task is None:
        _say(draft, f"{address}, I can't find that item any more.", f"{address_hi}, वो काम अब नहीं मिल रहा।")
        return
    try:
        if intent == "update_task":
            text = " ".join(str(cmd.get("note_text") or cmd.get("notes") or "").split())
            if not text:
                draft["target_candidates"] = []
                _ask(draft, f"{address}, what should the update on '{task.title}' say?", f"{address_hi}, '{task.title}' पर क्या अपडेट लिखूँ?")
                return
            if not isinstance(task, SharedTask):
                _say(draft, f"{address}, that is your personal item; there is nobody to tell. I've added it to the notes.",
                     f"{address_hi}, ये आपका पर्सनल काम है; बताने के लिए कोई नहीं। नोट्स में जोड़ दिया।")
                task.notes = (task.notes + "\n" if task.notes else "") + text
                task.save(update_fields=["notes"])
                draft["booked"] = True
                return
            services.add_task_note(user, task.id, text)
            told = services.names_phrase([u for u in (task.created_by, task.assignee_user) if u is not None and u.id != user.id and u.is_active])
            _say(draft, "Noted." + (f" I've told {told}." if told else ""), "नोट कर लिया।" + (f" {told} को बता दिया।" if told else ""))
            draft["booked"] = True
        elif intent == "tick_step":
            idx = services.find_step(task, words or full_text)
            if idx is None:
                steps = "; ".join(s["text"] for s in task.steps[:6]) or "none"
                _ask(draft, f"{address}, which step of '{task.title}': {steps}?", f"{address_hi}, '{task.title}' का कौन सा स्टेप: {steps}?")
                return
            scope = "private" if isinstance(task, PrivateTask) else "shared"
            task = services.set_steps(user, scope, task.id, tick=(idx, True))
            steps = task.steps
            done, total = sum(1 for s in steps if s["done"]), len(steps)
            step = steps[idx]["text"]
            draft["booked"] = True
            if done == total:
                # The last step: the item itself is probably done; a yes completes it (the complete card).
                draft["action"] = "complete"
                draft["target"] = draft["targets"][0] = {**item, "version": task.version}
                _say(draft, f"{address}, {step} ticked: that was the last step of '{task.title}'. Mark it done?",
                     f"{address_hi}, {step} हो गया: '{task.title}' का आख़िरी स्टेप था। पूरा मार्क कर दूँ?")
            else:
                _say(draft, f"{address}, {step} ticked: {done} of {total} done on '{task.title}'.",
                     f"{address_hi}, {step} हो गया: '{task.title}' के {total} में से {done} पूरे।")
        else:
            word = str(cmd.get("setting_value") or "").strip().lower()
            approve = cmd.get("approve") if isinstance(cmd.get("approve"), bool) else word not in {"decline", "declined", "no", "nahi", "reject", "mana"}
            if isinstance(task, SharedTask) and task.kind != Kind.APPROVAL and task.assignee_user_id == user.id and approve:
                # "Bijli wale ka approve kar do" on plain work given to him: not an approval, an OK: it counts as seen,
                # whoever gave it is told, and its ringing stops everywhere.
                told = ""
                for alert in Alert.objects.filter(recipient=user, ref_type="shared_task", ref_id=str(task.id), seen_at__isnull=True):
                    out = services.mark_seen(user, alert, tell=True)
                    told = services.giver_words(out.recipient)[0] if out is not None else told
                draft["booked"], draft["settled"] = True, {"ref_type": "shared_task", "ref_id": str(task.id)}
                _say(draft, f"Noted: {task.title}." + (f" I've told {told} you've seen it." if told else ""),
                     f"नोट कर लिया: {task.title}।" + (f" {told} को बता दिया कि आपने देख लिया।" if told else ""))
                return
            if not isinstance(task, SharedTask) or task.kind != Kind.APPROVAL:
                _say(draft, f"{address}, '{task.title}' is not an approval.", f"{address_hi}, '{task.title}' कोई मंज़ूरी नहीं है।")
                return
            note = " ".join(str(cmd.get("note_text") or cmd.get("notes") or "").split())
            task = services.approve_task(user, task.id, approve, note)
            draft["settled"] = {"ref_type": "shared_task", "ref_id": str(task.id)}
            amt = services.rupees(task.amount)
            asker = services.giver_words(task.created_by)[0] if task.created_by_id and task.created_by_id != user.id else ""
            asker_hi = services.giver_words(task.created_by)[1] if asker else ""
            draft["booked"] = True
            if approve:
                _say(draft, f"Approved: {task.title}" + (f", {amt}" if amt else "") + "." + (f" {asker} has been told." if asker else ""),
                     f"मंज़ूर: {task.title}" + (f", {amt}" if amt else "") + "।" + (f" {asker_hi} को बता दिया।" if asker_hi else ""))
            else:
                _say(draft, f"Declined: {task.title}." + (f" {asker} has been told." if asker else ""),
                     f"नामंज़ूर: {task.title}।" + (f" {asker_hi} को बता दिया।" if asker_hi else ""))
    except services.ServiceError as err:
        _say(draft, f"Sorry {address}, {err.message}", f"माफ़ कीजिए {address_hi}, {err.message}")


def _draft_for(user: User, cmd: dict, intent: str, full_text: str, reply_language: str, ctx: dict, on_screen: dict | None,
               card: dict | None, history: list | None, include_private: bool, pending: list) -> dict:
    """One command (the main one, or one further item of a list) -> the draft the user confirms on screen."""
    address = services.address_of(user)
    address_hi = services.address_hi_of(user)
    sir, sir_hi = services.md_address(), services.md_address_hi()

    due_date = _safe_date(cmd.get("due_date", ""))
    due_time = _safe_time(cmd.get("due_time", ""))
    # "In 5 minutes": the exact moment from now, seconds included, so the reminder fires when he said and no earlier
    # (a lead would put it in the past; "tomorrow?" is never asked because the moment is ahead by construction).
    due_in = max(0, min(int(cmd.get("due_in_minutes") or 0), 7 * 24 * 60))
    exact_at = (tu.now_local() + timedelta(minutes=due_in)).replace(microsecond=0) if due_in else None
    if exact_at:
        due_date, due_time = exact_at.date().isoformat(), exact_at.strftime("%H:%M")
    if due_time and not due_date:
        due_date = tu.today_local().isoformat()
    is_reminder = cmd.get("kind") == "REMINDER" and intent in {"create_task", "pa_own"}
    kind = cmd.get("kind") if cmd.get("kind") in _KINDS else Kind.TASK
    priority = cmd.get("priority") if cmd.get("priority") in _PRIORITIES else Priority.NORMAL
    # "Abhi" / "now" / "turant" (this sentence, not the one before): on a task or a message it means do it right away,
    # so a clock time the model wrote for "now" is dropped (it is not a deadline, and it has not "already passed");
    # work given to someone right now is at least high priority. A meeting or call "abhi" starts now.
    said_now = bool(_NOW_WORDS.search(full_text if not cmd.get("_sub") else (cmd.get("title") or "")))
    now_local = tu.now_local()
    if said_now and not is_reminder and intent in {"create_task", "pa_own", "assign_to_person", "request_for_md", "send_alert",
                                                     "assign_to_team", "assign_to_staff", "needs_destination"}:
        moment = exact_at or (tu.combine_local(date.fromisoformat(due_date), time.fromisoformat(due_time)) if due_date and due_time else None)
        near = moment is not None and abs((moment - now_local).total_seconds()) <= NOW_WINDOW.total_seconds()
        if kind in (Kind.MEETING, Kind.CALL):
            if not moment or near:
                exact_at = now_local.replace(second=0, microsecond=0)
                due_date, due_time, due_in = exact_at.date().isoformat(), exact_at.strftime("%H:%M"), 0
        elif not moment or near:
            due_date, due_time, exact_at, due_in = "", "", None, 0
            if priority == Priority.NORMAL and intent in {"assign_to_person", "request_for_md", "assign_to_team", "assign_to_staff"}:
                priority = Priority.HIGH

    draft = {
        "engine": cmd.get("engine", "rules"),
        "intent": intent,
        "transcript": full_text,
        "action": "answer",
        "title": (cmd.get("title") or "").strip()[:200],
        "notes": (cmd.get("notes") or "").strip()[:2000],
        "kind": kind,
        "priority": priority,
        "due_date": due_date,
        "due_time": due_time,
        "due_at": exact_at.isoformat() if exact_at else "",       # the exact moment, when it was given as "in N minutes"
        "due_in_minutes": due_in,
        "due_label": (f"in {tu.minutes_phrase(due_in)} ({tu.fmt_time(exact_at)})" if exact_at else _due_label(due_date, due_time)),
        "duration_minutes": max(0, int(cmd.get("duration_minutes") or 0)) or None,
        "remind_before_minutes": 0 if exact_at else (max(0, int(cmd.get("remind_before_minutes") or 0)) or None),
        "snooze_until": "",     # snooze: when the reminder or alert comes back
        "announcement": (cmd.get("reminder_line") or "").strip()[:300],
        "staff": None,
        "staff_candidates": [],
        "category_key": "",
        "categories": [],
        "warnings": [],
        "pa_name": "",
        "team": None,
        "target": None,
        "targets": [],          # every item this applies to (complete / accept / decline / change / delete can take several)
        "target_candidates": [],
        "changes": {},          # change_task: the new values
        "people": [],           # everyone named in it (checked against staff, contacts and past tasks)
        "contacts_saved": [],   # people the speaker just explained, now remembered
        "question_hi": "",      # Devanagari version of a server-built question, for the Hindi voice
        "reply_en": "",         # a server-built reply and its Devanagari twin (see _say)
        "reply_hi": "",
        "schedule": None,       # diary check: clash / free slot / full day (see _advise_schedule)
        "overrides": {},        # confirm_pending: day / time to apply to the waiting card before saving
        "view": None,           # data the phone draws for this answer (timeline / chart / table), see datacards
        "screen_action": "",    # something to do on the app's screen (export, share, open an item, go somewhere)
        "setting_key": "",      # set_setting
        "setting_value": "",
        "needs_clarification": bool(cmd.get("needs_clarification")),
        "question": (cmd.get("clarification_question") or "").strip(),
        "spoken_reply": (cmd.get("spoken_reply") or "").strip(),
        "ask_text": "",       # general question for /assistant/ask/
        "memory_text": "",    # fact to remember (after the user confirms)
        "reply_language": reply_language,
        "speak_text": "",     # what the voice says (Devanagari when the reply is Hindi)
        "speak_lang": "en",
        "done_reply": (cmd.get("done_reply") or "").strip()[:300],  # said after a successful save
        "done_speak": "",
        "done_lang": "en",
    }

    # A meeting or call with its day and time needs nothing more from him: not "with whom?", not "how long?" (his
    # usual length is used and said). The model's own question is dropped; the server still asks what matters
    # (a name nobody knows, a time already gone, a clash).
    if intent in {"create_task", "pa_own", "meet_with_person"} and kind in (Kind.MEETING, Kind.CALL) and due_date and due_time \
            and draft["needs_clarification"]:
        draft["needs_clarification"], draft["question"], draft["spoken_reply"] = False, "", ""
        draft["title"] = draft["title"] or ("Call" if kind == Kind.CALL else "Meeting")

    summary_hi = ""  # Hindi twin of a server-written answer (lists and charts), for the Hindi voice
    draft["assignees"] = []      # the people on the team it is for (person_task / person_meeting / message)
    draft["message"] = ""        # a message's own words, kept whole
    # Nov 2026: how often it repeats (read by the server from the speaker's words), the checklist, the amount.
    anchor = date.fromisoformat(due_date) if due_date else None
    draft["repeat"] = recurrence.parse_words(str(cmd.get("repeat_words") or ""), anchor=anchor) if not is_reminder else ""
    draft["repeat_label"], draft["repeat_label_hi"] = recurrence.describe(recurrence.settle(draft["repeat"], anchor or tu.today_local()))
    draft["steps"] = _steps_of(cmd.get("steps"))
    amount = services.clean_amount(cmd.get("amount"))
    draft["amount"] = float(amount) if amount is not None else None
    draft["amount_label"] = services.rupees(amount)

    if intent == "send_alert":
        _prepare_message(user, cmd, draft, exact_at, address, address_hi)
    elif intent == "create_task":
        draft["action"] = "private_task"
    elif intent == "request_for_md":
        draft["action"] = "md_request"
    elif intent == "pa_own":
        # A team member's own: their PERSONAL items stay theirs alone; their own WORK goes on their list, where the MD
        # (who sees all work) can see it. A plain reminder is always theirs alone.
        draft["action"] = "private_task" if (cmd.get("personal") or is_reminder) else "own_task"
    elif intent == "assign_to_staff":
        draft["action"] = "delegation"
        _prepare_delegation(draft, cmd, user, address, address_hi)
    elif intent == "assign_to_team":
        team_name = str(cmd.get("team_name") or "all")
        # "Sab staff ko bolo" is the TaskPanel staff list; "sab ko" / "everyone" / a department is the team first.
        wants_staff = bool(services.STAFF_GROUP.search(team_name) or services.STAFF_GROUP.search(str(cmd.get("staff_name") or ""))
                           or re.search(r"\b(sab|all|saare|sare|poore|pure|sabhi)\s+staff\b", full_text, re.IGNORECASE))
        group, _label = ([], "") if wants_staff else services.find_group(team_name, exclude=user)
        if wants_staff:
            cmd["team_name"] = "all" if services.STAFF_GROUP.search(team_name) or team_name in ALL_STAFF_WORDS else team_name
        if not user.is_md:
            group = [p for p in group if not p.is_md]  # work for "everyone" from a colleague never lands on the MD
        if group:
            draft["action"] = "person_task"
            _prepare_people(draft, {**cmd, "recipients": [], "staff_name": ""}, user, address, address_hi,
                            group=cmd.get("team_name") or "all")
            if not user.is_md:
                draft["assignees"] = [a for a in draft["assignees"] if a["id"] in {p.id for p in group}]
        else:
            draft["action"] = "team_delegation"   # nobody on the team: the TaskPanel staff of that department
            _prepare_team(draft, cmd, address, address_hi)
    elif intent in {"assign_to_person", "meet_with_person"}:
        meeting = intent == "meet_with_person"
        draft["action"] = "person_meeting" if meeting else "person_task"
        if meeting and draft["kind"] not in (Kind.MEETING, Kind.CALL):
            draft["kind"] = Kind.MEETING
        _prepare_people(draft, cmd, user, address, address_hi)
        if meeting and draft["assignees"] and not draft["title"]:
            draft["title"] = f"Meeting with {draft['assignees'][0]['name']}"
    elif intent == "needs_destination":
        draft["action"] = "choose_destination"
        draft["needs_clarification"] = True
        if cmd.get("intent") != "needs_destination":
            draft["question"] = ""  # the model was asking something else; whose it is comes first
        if not draft["question"]:
            if user.is_md:
                _ask(draft, f"{address}, should I keep this for you, or give it to someone on the team?",
                     f"{address_hi}, इसे आपके लिए रखूँ, या टीम में किसी को दूँ?")
            else:
                _ask(draft, f"{address}, is this for {sir}, for you, or for someone on the team?",
                     f"{address_hi}, ये {sir_hi} के लिए है, आपके लिए, या टीम में किसी के लिए?")
    elif intent in {"accept_request", "decline_request"}:
        draft["action"] = intent
        ids = {r["id"]: r for r in pending}
        chosen = _chosen(cmd, ids)
        verb = "accept" if intent == "accept_request" else "decline"
        verb_hi = "मंज़ूर कर दूँ" if intent == "accept_request" else "मना कर दूँ"
        if chosen:
            draft["targets"] = chosen
        elif len(pending) == 1:
            draft["targets"] = [pending[0]]
        elif pending:
            draft["target_candidates"] = pending[:5]
            names = "; ".join(r["title"] for r in pending[:3])
            _ask(draft, f"{address}, which request? {names}. Or all of them?", f"{address_hi}, कौन सी रिक्वेस्ट? {names}। या सभी?")
        else:
            draft["action"] = "answer"
            _say(draft, f"{address}, there are no pending requests right now.", f"{address_hi}, अभी कोई रिक्वेस्ट पेंडिंग नहीं है।")
        if draft["targets"]:
            draft["target"] = draft["targets"][0]
            if len(draft["targets"]) == 1:
                _say(draft, f"{address}, {verb} the request: {draft['target']['title']}?",
                     f"{address_hi}, रिक्वेस्ट {draft['target']['title']} {verb_hi}?")
            else:
                names = "; ".join(t["title"] for t in draft["targets"])
                _say(draft, f"{address}, {verb} these {len(draft['targets'])} requests: {names}?",
                     f"{address_hi}, ये {len(draft['targets'])} रिक्वेस्ट {verb_hi}: {names}?")
    elif intent in {"update_task", "tick_step", "approve_item"}:
        _act_on_item(user, cmd, intent, draft, ctx, on_screen, full_text, address, address_hi)
    elif intent == "complete_task":
        draft["action"] = "complete"
        open_items = ctx["open_items"]["overdue"] + ctx["open_items"]["today"] + ctx["open_items"]["upcoming"]
        by_id = {i["id"]: i for i in open_items}
        chosen = _chosen(cmd, by_id)
        if not chosen and (cmd.get("target_refs") or cmd.get("target_ref")):
            chosen = _chosen(cmd, _full_items(user))  # pointed at by id, further down than the model's context carries
        # "Mark the second one done" / "pehla wala ho gaya": the card on screen, or the list answered a moment ago.
        chosen = _pointed(user, on_screen, full_text, chosen, _last_items(ctx))
        matches = chosen or _match_items(draft["title"] or full_text, open_items)
        if chosen or len(matches) == 1:
            draft["targets"] = matches
            draft["target"] = matches[0]
            if len(matches) == 1:
                _say(draft, f"{address}, mark '{matches[0]['title']}' as done?", f"{address_hi}, '{matches[0]['title']}' पूरा हुआ मार्क कर दूँ?")
            else:
                names = "; ".join(m["title"] for m in matches)
                _say(draft, f"{address}, mark these {len(matches)} as done: {names}?",
                     f"{address_hi}, ये {len(matches)} पूरे हुए मार्क कर दूँ: {names}?")
        else:
            draft["target_candidates"] = matches[:5]
            if matches:
                names = _named(matches)
                _ask(draft, f"{address}, which one did you finish: {names}. Or both?", f"{address_hi}, कौन सा पूरा हुआ: {names}। या दोनों?")
            else:
                _ask(draft, f"{address}, which task did you finish?", f"{address_hi}, कौन सा टास्क पूरा हुआ?")
    elif intent in EDIT_ACTIONS:
        draft["action"] = intent
        open_items = ctx["open_items"]["overdue"] + ctx["open_items"]["today"] + ctx["open_items"]["upcoming"]
        by_id = {i["id"]: i for i in open_items}
        chosen = _chosen(cmd, by_id)
        if not chosen and (cmd.get("target_refs") or cmd.get("target_ref")):
            # Pointed at by id, but further down the list than the model's context carries: found in full.
            chosen = _chosen(cmd, _full_items(user))
        # "Delete it" / "ye hata do" with a card on screen: the card's items are what "it" means.
        chosen = _pointed(user, on_screen, full_text, chosen, _last_items(ctx))
        matches = chosen or _match_items(full_text, open_items)
        # "Saade das wali ko 11 baje kar do", "4 baje wali hata do": named by the clock (25 Nov 2026).
        timed = _time_targets(full_text, user) if intent in ("change_task", "delete_task") and not chosen else []
        if timed and len(matches) != 1:
            chosen = [timed[0][0]]
            matches = chosen
        # "… aur uske baad wali ko 1 baje": two moves in one breath, each by the clock, done at once when neither
        # lands on another meeting (specific = done; his rule).
        both = [(t, n) for t, n in timed if n] if intent == "change_task" and len(timed) >= 2 else []
        if len(both) >= 2 and (_recipients_of(cmd) or draft.get("needs_clarification") or not _moves_clear(user, both)):
            both = []
        if intent == "change_task" and len(both) >= 2:
            from . import actions  # noqa: PLC0415 — actions imports this module
            moves, refs = [], []
            for it, hhmm in both:
                start = _starts(it)
                moves.append({"id": it["id"], "scope": it.get("scope") or "shared", "title": it["title"], "due_date": start.date().isoformat(), "due_time": hhmm})
                refs.append({"type": "moved", "scope": it.get("scope") or "shared", "id": it["id"],
                             "before": {"due_date": start.date().isoformat(), "due_time": start.strftime("%H:%M")}})
            failed = _apply_moves(user, moves)
            done = [m for m in moves if m["title"] not in failed]
            if done:
                actions.remember_done(user, [r for r, m in zip(refs, moves) if m["title"] not in failed], done[0]["title"])
            draft["targets"], draft["target"] = [t for t, _n in both], both[0][0]
            draft["action"], draft["card_done"], draft["booked"], draft["undo"] = "answer", True, bool(done), bool(done)
            said_en = "; ".join(f"{m['title']} at {tu.fmt_time(tu.combine_local(date.fromisoformat(m['due_date']), time.fromisoformat(m['due_time'])))}" for m in done)
            said_hi = "; ".join(f"{m['title']} {tu.fmt_time_hi(tu.combine_local(date.fromisoformat(m['due_date']), time.fromisoformat(m['due_time'])))}" for m in done)
            en = f"Done: {said_en}." if done else ""
            hi = f"हो गया: {said_hi}।" if done else ""
            if failed:
                en = (en + f" Could not move {', '.join(failed)}; it was changed elsewhere.").strip()
                hi = (hi + f" {', '.join(failed)} नहीं हिल पाई, किसी और ने बदली थी।").strip()
            _say(draft, en, hi)
        elif intent == "delete_task" and (chosen or len(matches) == 1) and not draft.get("needs_clarification"):
            # Deleting is done at once (a cancel, never an erase): "undo" brings it back. No "shall I?".
            done, failed, requests = _cancel_now(user, matches)
            draft["targets"], draft["target"] = done, done[0] if done else None
            draft["action"], draft["card_done"], draft["booked"], draft["undo"] = "answer", True, bool(done), bool(done)
            names = _named(done, 5)
            if done and not failed and not requests:
                _say(draft, (f"Deleted {names}. It's cancelled, not erased: say undo to bring it back." if len(done) == 1
                             else f"Deleted {len(done)}: {names}. Say undo to bring them back."),
                     (f"{names} हटा दिया। कैंसल हुआ है, मिटा नहीं: वापस लाने के लिए बोलिए undo।" if len(done) == 1
                      else f"{len(done)} हटा दिए: {names}। वापस लाने के लिए बोलिए undo।"))
            elif requests and not done:
                _say(draft, f"{address}, that is {sir}'s own work: I've asked {sir} to cancel it.",
                     f"{address_hi}, ये {sir_hi} का अपना काम है: {sir_hi} से कैंसल करने को कहा है।")
            else:
                panel = [f for f in failed if f.get("why") == "panel"]
                other = [f for f in failed if f.get("why") != "panel"]
                left, in_panel = _named(other, 5), "; ".join(f"{f['title']} ({f.get('who') or 'staff'})" for f in panel[:4])
                _say(draft, ((f"Deleted {names}." if done else "") + (f" Could not delete {left}: it has changed, try again." if other else "")
                             + (f" {in_panel} stays in the staff panel: I can't take a panel task back from here; it has to be cancelled in the panel." if panel else "")
                             + (f" {requests} asked of {sir}." if requests else "")).strip(),
                     ((f"{names} हटा दिया।" if done else "") + (f" {left} नहीं हटा: वो बदल गया है, फिर कहिए।" if other else "")
                      + (f" {in_panel} पैनल में ही रहेगा: पैनल का टास्क यहाँ से वापस नहीं लिया जा सकता, उसे पैनल में ही कैंसल करना होगा।" if panel else "")).strip())
        elif chosen or len(matches) == 1:
            draft["targets"] = matches
            draft["target"] = matches[0]
            names = "; ".join(m["title"] for m in matches)
            swap = _swap_of(cmd, matches) if intent == "change_task" else None
            if swap:
                (a, a_when), (b, b_when) = swap
                draft["targets"], draft["target"] = [a], a
                draft["title"] = a["title"]
                draft["changes"] = {"due_date": tu.to_local(b_when).date().isoformat(), "due_time": tu.to_local(b_when).strftime("%H:%M")}
                other = {"action": "change_task", "intent": "change_task", "title": b["title"], "targets": [b], "target": b,
                         "changes": {"due_date": tu.to_local(a_when).date().isoformat(), "due_time": tu.to_local(a_when).strftime("%H:%M")},
                         "due_label": _due_label(tu.to_local(a_when).date().isoformat(), tu.to_local(a_when).strftime("%H:%M")),
                         "kind": b.get("kind") or Kind.MEETING, "warnings": [], "needs_clarification": False}
                draft["batch"] = [other]
                draft["swap"] = True
                _say(draft, f"{address}, swap them: '{a['title']}' to {tu.fmt_time(b_when)} and '{b['title']}' to {tu.fmt_time(a_when)}?",
                     f"{address_hi}, दोनों की अदला-बदली: '{a['title']}' {tu.fmt_time_hi(b_when)} और '{b['title']}' {tu.fmt_time_hi(a_when)} कर दूँ?")
            elif intent == "change_task" and len(matches) > 1 and ({"due_date", "due_time"} & _changes_from(cmd, full_text).keys()) \
                    and sum(1 for m in matches if (m.get("kind") in (Kind.MEETING, Kind.CALL))) > 1:
                # "Dono 12 baje kar do": two meetings cannot share a time. Ask which one, change nothing.
                draft["targets"], draft["target"] = [], None
                draft["target_candidates"] = matches[:5]
                _ask(draft, f"{address}, two meetings cannot be at the same time. Which one should I move: {names}?",
                     f"{address_hi}, दो मीटिंग एक ही समय पर नहीं हो सकतीं। कौन सी बदलूँ: {names}?")
            elif intent == "change_task":
                draft["changes"] = _changes_from(cmd, full_text)
                # "Nikki ko bolo Sharmaji wali meeting abhi arrange karwa de": someone on the team is asked to make
                # the change; the item stays as it is until they confirm (see _prepare_arrange).
                askers = [p for p in (_team_person(user, n)[0] for n in _recipients_of(cmd)) if p is not None and p.id != user.id]
                if askers and len(matches) == 1 and not draft["changes"]:
                    # "Ye task Nikki ko de do" / "hand it over to Nikki": the item itself goes to them, now.
                    _hand_over(user, draft, askers[0], matches[0], address, address_hi)
                elif len(matches) == 1 and not askers and _WHENEVER.search(full_text) \
                        and not ({"title", "priority", "kind", "duration_minutes"} & draft["changes"].keys()):
                    # "Is meeting ko aage kabhi bhi rakh do" / "jab free ho tab": the next free time, done at once.
                    _move_to_free_slot(user, draft, matches[0], address, address_hi)
                elif not draft["changes"]:
                    _ask(draft, f"{address}, what should I change about '{names}': the time, the day, the priority or the name?",
                         f"{address_hi}, '{names}' में क्या बदलूँ: समय, दिन, प्रायोरिटी या नाम?")
                elif askers and len(matches) == 1:
                    _prepare_arrange(user, draft, askers[0], matches[0], address, address_hi)
                elif len(matches) == 1:
                    # One item, a clear change: done at once, undo for a minute (his rule: specific = done; 25 Nov 2026).
                    _change_now(user, draft, matches[0], address, address_hi)
                else:
                    _say(draft, f"{address}, {describe_changes(draft['changes'])} for '{names}'?",
                         f"{address_hi}, '{names}' {describe_changes_hi(draft['changes'])}?")
            else:
                # Reached only when the cancel above could not run (a rough reading): the card asks.
                names = _named(matches, 5)
                _say(draft, f"{address}, delete these {len(matches)}: {names}?", f"{address_hi}, ये {len(matches)} हटा दूँ: {names}?")
        else:
            listed = list(on_screen.get("items") or []) if isinstance(on_screen, dict) else []
            listed = listed or _last_items(ctx)  # no card: the list JARVIS answered with a moment ago
            shown = _full_items(user) if listed else {}
            on_card = [shown[i["id"]] for i in listed if isinstance(i, dict) and i.get("id") in shown]
            if not matches and on_card:
                matches = on_card  # nothing named: the choice is among what is on the screen
            draft["target_candidates"] = matches[:5]
            verb = "change" if intent == "change_task" else "delete"
            verb_hi = "बदलूँ" if intent == "change_task" else "हटाऊँ"
            last_jarvis = next((t.get("text", "") for t in reversed(ctx.get("conversation") or []) if t.get("role") == "jarvis"), "")
            if ctx.get("choices") or re.search(r"which (?:one|task) should I", last_jarvis, re.IGNORECASE):
                # "Which one?" was asked already and the answer fitted none: never a third time (his complaint, 25 Nov
                # 2026). The question is withdrawn; he names it or says its time and it is done then.
                draft["action"], draft["needs_clarification"], draft["question"], draft["target_candidates"] = "answer", False, "", []
                _say(draft, f"{address}, I'll leave it. Say its name or its time, like 'saade das wali'.",
                     f"{address_hi}, रहने देता हूँ। नाम या टाइम बोल दीजिए, जैसे 'साढ़े दस वाली'।")
            elif matches:
                names = _named(matches)
                _ask(draft, f"{address}, which one should I {verb}: {names}? Or all of them?", f"{address_hi}, कौन सा {verb_hi}: {names}? या सभी?")
            else:
                _ask(draft, f"{address}, which task should I {verb}?", f"{address_hi}, कौन सा टास्क {verb_hi}?")
    elif intent == "set_setting":
        draft["action"] = "set_setting"
        key = (cmd.get("setting_key") or "").strip()
        value = (cmd.get("setting_value") or "").strip()
        try:
            patch = services.expand_pref_patch({key: value}, services.get_prefs(user)) if key else {}
            clean = dict(services.coerce_pref(k, v) for k, v in patch.items())
            if not clean:
                raise services.ServiceError("invalid", "Which setting should I change?", 422)
            draft["setting_key"] = key
            draft["setting_value"] = value
            draft["setting_patch"] = clean
            if key == "alertsSilent":
                # The silent switch: one plain line of what was done, and how to get the updates meanwhile.
                en, hi = services.describe_alerts_silent(clean.get("alertsSilentFrom", ""), clean.get("alertsSilentUntil", ""))
                _say(draft, en, hi)
            elif not draft["spoken_reply"]:
                what = ", ".join(services.describe_pref(k, v) for k, v in clean.items())
                _say(draft, f"Done: {what}.", f"हो गया: {what}।")
        except services.ServiceError as err:
            _ask(draft, f"{address}, {err.message}")
    elif intent == "organise":
        # Departments, their people, sections, and moving work into a section: read in full by core/organise.py.
        # Making and adding happen at once (undo for a minute); removing, deleting and merging ask first.
        from . import organise  # noqa: PLC0415 — organise imports this module's neighbours
        draft["action"], draft["needs_clarification"], draft["question"], draft["spoken_reply"] = "answer", False, "", ""
        try:
            result = organise.plan(user, full_text, on_screen)
        except services.ServiceError as err:
            result = {"ask": f"{address}, {err.message}", "ask_hi": f"{address_hi}, {err.message}"}
        if result.get("nothing"):
            _say(draft, f"{address}, I didn't understand what to organise. Say, for example, 'Farm department banao aur Kiran ko add kar do'.",
                 f"{address_hi}, समझ नहीं आया क्या बदलना है। जैसे बोलिए, 'Farm department banao aur Kiran ko add kar do'।")
        elif result.get("ask"):
            _ask(draft, result["ask"], result.get("ask_hi", ""))
        elif result.get("confirm"):
            draft["action"] = "organise"
            draft["organise"] = result["plan"]
            draft["title"] = organise.describe(result["plan"])
            _ask(draft, result["question"], result.get("question_hi", ""))
        else:
            draft["booked"] = True  # the lists change: the phone refreshes them
            if result.get("view"):
                draft["view"] = result["view"]
                services.remember_last_view(user, result["view"].get("request") or {}, result["view"].get("summary", ""))
            if result.get("en"):
                _say(draft, result["en"], result.get("hi", ""))
            elif result.get("view"):
                draft["spoken_reply"], summary_hi = result["view"].get("summary", ""), result["view"].get("summary_hi", "")
            if result.get("undo"):
                from . import actions  # noqa: PLC0415
                actions.remember_done(user, result["undo"], draft["title"] or "the last change")
    elif intent == "briefing":
        draft["action"] = "briefing"
        if not draft["spoken_reply"]:
            _say(draft, f"Here is your briefing, {address}.", f"{address_hi}, ये रही आपकी ब्रीफ़िंग।")
        draft["view"] = datacards.build(user, "today", include_private)
    elif intent == "general_question":
        # Answered by /assistant/ask/ (web search). The answering step asks for missing details itself.
        draft["action"] = "ask"
        draft["ask_text"] = ((cmd.get("question") or "").strip() or full_text)[:1000]
        draft["needs_clarification"] = False
        draft["question"] = ""
        if not draft["spoken_reply"]:
            _say(draft, f"One moment, {address}.", f"एक सेकंड {address_hi}, देख रहा हूँ।")
    elif intent == "remember":
        draft["action"] = "remember"
        draft["memory_text"] = " ".join((cmd.get("memory_text") or "").split())[:300]
        if not draft["memory_text"]:
            _ask(draft, f"{address}, what should I remember?", f"{address_hi}, क्या याद रखूँ?")
        elif not draft["spoken_reply"]:
            _say(draft, f"{address}, I'll remember this: {draft['memory_text']} Okay?",
                 f"{address_hi}, मैं ये याद रखूँगा: {draft['memory_text']} ठीक है?")
    elif intent == "confirm_pending":
        draft["action"] = "confirm_pending"  # the phone saves the draft it is holding
        draft["needs_clarification"] = False
        draft["question"] = ""
        result = _confirm_with_pending(user, cmd, card, address, draft, text=full_text)
        if result is not draft:
            return result  # the new time collides too: a fresh question, same card
        if draft["action"] != "confirm_pending":
            return draft   # settled on the server (a clash of his own): the finished line, and what follows it
    elif intent == "cancel_pending":
        draft["action"] = "cancel_pending"
        draft["needs_clarification"] = False
        draft["question"] = ""
        if _hard_question(card):
            # "Nahi" to the clash question drops the one being added; the rest said with it, and anything that came in
            # while it waited, still goes through (the next clash, if any, is asked now).
            title = card.get("title") or "it"
            return _after_card(user, draft, card, address, f"Dropped {title}.", f"{title} छोड़ दिया।", settled=False)
        if cmd.get("_drop_choices"):
            _say(draft, "Okay, leaving it.", "ठीक है, रहने देता हूँ।")  # "nahi" to "which one?": the question is withdrawn
        elif not draft["spoken_reply"]:
            _say(draft, "Cancelled. Nothing was saved.", "कैंसल कर दिया। कुछ सेव नहीं हुआ।")
    elif intent == "snooze":
        # "Later": the reminder or alert JARVIS just spoke comes back when he said: a duration, a moment, or his
        # usual snooze. The phone (or the background conversation) applies it to the thing that was asked about.
        draft["action"] = "snooze"
        draft["needs_clarification"] = False
        draft["question"] = ""
        prefs = services.get_prefs(user)
        now_local = tu.now_local()
        minutes = max(0, min(int(cmd.get("snooze_minutes") or 0), 7 * 24 * 60))
        if minutes:
            until = now_local + timedelta(minutes=minutes)
            services.set_pref_quiet(user, "snoozeMinutes", max(1, min(minutes, 1440)))  # learned: his usual "later"
        elif due_date and due_time:
            until = tu.combine_local(date.fromisoformat(due_date), time.fromisoformat(due_time))
        elif due_date:
            until = tu.combine_local(date.fromisoformat(due_date), services.day_reminder_time(prefs))
        else:
            until = now_local + timedelta(minutes=int(prefs.get("snoozeMinutes", 15)))
        if until <= now_local:
            until += timedelta(days=1)  # "4 baje" said at 5 PM means tomorrow at 4
        draft["snooze_until"] = until.replace(microsecond=0).isoformat()
        _say(draft, f"I'll remind you {services.moment_label(until)}.",
             f"{services.moment_label_hi(until)} याद दिला दूँगा।")
    elif intent == "dismiss_alert":
        draft["action"] = "dismiss"  # the phone clears the alert on screen
        draft["needs_clarification"] = False
        draft["question"] = ""
        if not draft["spoken_reply"]:
            _say(draft, "Done.", "ठीक है।")
    elif intent == "screen_action":
        # Voice works the screen: the app does it, nothing is saved or changed on the server.
        act = cmd.get("screen_action") if cmd.get("screen_action") in _SCREEN_ACTIONS else ""
        draft["action"] = "screen" if act else "answer"
        draft["screen_action"] = act
        draft["needs_clarification"] = False
        draft["question"] = ""
        if act in ("export_pdf", "export_csv", "share", "send_list") and not on_screen:
            draft["action"], draft["screen_action"] = "answer", ""
            _say(draft, f"{address}, there is no list on screen. Ask me for one first, then I can download, share or send it.",
                 f"{address_hi}, स्क्रीन पर कोई लिस्ट नहीं है। पहले कोई लिस्ट माँगिए, फिर मैं डाउनलोड, शेयर या भेज सकता हूँ।")
        elif act == "send_list":
            # "Ye list Nikki ko bhej do": the card on screen, rebuilt here from its filters, goes as a message.
            draft["action"], draft["screen_action"] = "answer", ""
            _send_list(user, cmd, draft, on_screen, include_private, address, address_hi)
        elif act == "open_walkie":
            # "Mansi se walkie par baat karo": the app opens the talk screen on the people named (looked up here).
            people = []
            for raw in _recipients_of(cmd):
                found = services.find_people(raw, exclude=user)
                if found["status"] in ("known", "close"):
                    people += found["people"]
                elif found["status"] == "ambiguous":
                    draft["action"], draft["screen_action"] = "answer", ""
                    _ask(draft, f"{address}, which {raw}: {' or '.join(found['options'])}?")
                    break
                else:
                    people += services.find_group(raw, exclude=user)[0]
            else:
                if not people and cmd.get("team_name"):
                    people = services.find_group(str(cmd["team_name"]), exclude=user)[0]
                draft["assignees"] = [{"id": u.id, "name": u.spoken_name} for u in people]
                who = services.names_phrase(people) if people else ""
                _say(draft, f"Walkie-talkie{f' with {who}' if who else ''}, {address}. Hold to talk.",
                     f"{who + ' के साथ ' if who else ''}वॉकी-टॉकी, {address_hi}। बोलने के लिए दबाए रखिए।")
        elif act == "open_item":
            known = {i["id"]: i for i in ctx["open_items"]["overdue"] + ctx["open_items"]["today"] + ctx["open_items"]["upcoming"]}
            for i in (on_screen or {}).get("items", []):
                known.setdefault(i["id"], i)
            chosen = _chosen(cmd, known)
            if chosen:
                draft["target"], draft["targets"] = chosen[0], chosen[:1]
                if not draft["spoken_reply"]:
                    _say(draft, f"Opening {chosen[0]['title']}.", f"{chosen[0]['title']} खोल रहा हूँ।")
            else:
                draft["action"], draft["screen_action"] = "answer", ""
                _say(draft, f"{address}, which one should I open?", f"{address_hi}, कौन सा खोलूँ?")
        elif not act:
            _say(draft, f"Sorry {address}, I can't do that on the screen yet.", f"माफ़ कीजिए {address_hi}, ये अभी स्क्रीन पर नहीं कर सकता।")
        if not draft["spoken_reply"]:
            en = {"export_pdf": f"Making the PDF, {address}.", "export_csv": f"Making the sheet, {address}.",
                  "share": f"Opening share, {address}.", "open_settings": f"Opening settings, {address}."}.get(act, f"Okay {address}.")
            hi = {"export_pdf": f"PDF बना रहा हूँ, {address_hi}।", "export_csv": f"शीट बना रहा हूँ, {address_hi}।",
                  "share": f"शेयर खोल रहा हूँ, {address_hi}।", "open_settings": f"सेटिंग्स खोल रहा हूँ, {address_hi}।"}.get(act, f"ठीक है {address_hi}।")
            _say(draft, en, hi)
    elif intent == "undo":
        # "Undo" / "wapas lo" / "galti ho gayi, mat bhejo": what JARVIS saved or sent a moment ago is taken back.
        from . import actions  # noqa: PLC0415 — actions imports this module
        draft["action"], draft["needs_clarification"], draft["question"] = "answer", False, ""
        try:
            done = actions.undo_last(user)
            draft["booked"] = bool(done["undone"])  # the lists change: the phone refreshes them
            _say(draft, done["en"], done["hi"])
        except services.ServiceError:
            _say(draft, f"{address}, there is nothing to undo right now.", f"{address_hi}, अभी वापस लेने को कुछ नहीं है।")
    elif intent == "end_conversation":
        draft["action"] = "end"
        draft["needs_clarification"] = False
        draft["question"] = ""
        if not draft["spoken_reply"]:
            # His rule (28 Nov 2026): never offer more help; the old "Just say Hey JARVIS whenever you need me" went.
            _say(draft, "Okay.", "ठीक है।")
    else:
        draft["action"] = "answer"
        # The answer path (core/ask.py, 24 Nov 2026): a question is answered in one exact sentence from the facts by
        # the strongest model with read-only lookups; the items it spoke about become the cursor for "isko" /
        # "iske baad". "Dikhao" / "list" keep the card path below, and so does any failure to reach the model.
        asked = ask.try_answer(user, full_text, ctx, include_private, on_screen, address, address_hi) \
            if intent == "query" and not cmd.get("_reasked") else None
        if asked is not None and asked.get("do"):
            # Not a question: an instruction filed as one ("QTC Developer 2 ko bolo…" sent by the voice as show). The
            # brain re-reads the words and acts (build_draft); the template answer below stands only if that fails.
            draft["_reinterpret"] = True
            asked = None
        if asked is not None:
            _say(draft, asked["en"], asked["hi"])
            if asked.get("view"):
                draft["view"] = asked["view"]
            services.remember_last_view(user, {"kind": "ask", "question": full_text[:120]}, asked["en"],
                                        has_private=any(a.get("scope") == "private" for a in asked["about"]),
                                        items=asked["about"], about=asked.get("person") or "",
                                        cursor=0 if asked["about"] else None)
        elif intent == "query":
            # The spoken answer is short; the screen gets the data (timeline, chart or table) that fits the question.
            # The model only fills in a request form (which template, whose, which period); the server fills the
            # template from the database, so the same chart serves every person and every day.
            kind = cmd.get("view_kind") if cmd.get("view_kind") in datacards.VIEW_KINDS else datacards.guess_kind(full_text)
            if kind in ("staff", "tasks", "stats", "performance", "pending") and _PEOPLE_LIST.search(full_text) and not _WORK_WORDS.search(full_text):
                kind = "people"  # "staff list dikhao" asks for the PEOPLE, whatever the model filed it under; work needs a work word
            if kind == "busy" and str(cmd.get("view_who") or "").strip().lower() not in {"", "me", "self", "mine", "md", "sir"}:
                # "Is Suraj free?": the busy view is the speaker's own diary; another person's day is their list.
                kind = "today"
            # The items he pointed at ("that meeting", "the second one"): only ids JARVIS itself has shown or listed.
            known = {i["id"] for i in ctx["open_items"]["overdue"] + ctx["open_items"]["today"] + ctx["open_items"]["upcoming"]}
            known |= {i["id"] for i in (on_screen or {}).get("items", [])}
            listed = _last_items(ctx)  # the list answered a moment ago, when the phone sent no card
            remembered = {i["id"] for i in listed} - known
            known |= remembered
            ids = [r for r in (cmd.get("target_refs") or []) if isinstance(r, str) and r in known]
            if not ids and cmd.get("target_ref") in known:
                ids = [cmd["target_ref"]]
            if not ids and listed and not (on_screen or {}).get("items") and _ordinal_index(full_text) is not None:
                # "Doosra wala kab hai?": that place in the list answered a moment ago.
                ids = [i["id"] for i in _pointed(user, None, full_text, [], listed)]
            if any(r in remembered for r in ids):
                full = _full_items(user)  # a remembered id must still be an item this person may act on
                ids = [r for r in ids if r not in remembered or r in full]
            # A task is not a meeting. Asked for "tasks" (and not meetings or calls as well), the list is tasks only;
            # asked for "kaam", "plan" or "schedule", it is everything. And "mere tasks" is everything on the
            # speaker's list, whoever gave it: only "mere APNE" narrows it to what they added themselves.
            types = [t for t in (cmd.get("view_types") or []) if isinstance(t, str)]
            # Only for the two general lists; the special views (pending, personal, official…) keep their own shape.
            general = kind in {"tasks", "today"}
            if not types and general and _TASK_WORD.search(full_text) and not _MEETING_WORD.search(full_text):
                types = ["TASK", "PAYMENT", "FOLLOW_UP"]
            from_whom = cmd.get("view_from_whom")
            if from_whom == "me" and general and not _OWN_WORD.search(full_text):
                from_whom = ""
            # "Last 10 minutes" for notifications and approvals: the span rides in due_in_minutes. "Inme se kitne
            # meetings ke liye" after that list keeps its span (the model tends to drop it) unless a day was named.
            minutes = due_in if kind in ("alerts", "approvals") else 0
            prev = (on_screen or {}).get("filters") or (ctx.get("last_list") or {}).get("filters") or {}
            if not minutes and kind in ("alerts", "approvals") and not cmd.get("view_from") and isinstance(prev, dict) \
                    and prev.get("kind") == kind and prev.get("minutes") and _AMONG_WORD.search(full_text):
                minutes = int(prev["minutes"])
            who = cmd.get("view_who")
            about = str((ctx.get("last_list") or {}).get("about") or "")
            if not who and about and _PRONOUN.search(full_text):
                who = about  # "what tasks does she have?" right after an answer about Nikki
            request = {"who": who, "from": cmd.get("view_from"), "to": cmd.get("view_to"),
                       "by": cmd.get("view_by"), "filter": cmd.get("view_filter"), "group": cmd.get("view_group"),
                       "types": types, "from_whom": from_whom,
                       "priority": cmd.get("view_priority"), "words": cmd.get("view_words"), "ids": ids,
                       "minutes": minutes}
            view = datacards.build(user, kind, include_private, params=request, missing=cmd.get("view_missing") or "")
            if view and view.get("ask"):
                # "Ramesh" fits two people: ask which, show nothing yet.
                draft["needs_clarification"] = True
                draft["question"], draft["question_hi"] = view["ask"], view.get("ask_hi", "")
                view = None
            elif view and view.get("summary"):
                # The sentence comes from the real numbers, never from the model's own counting.
                draft["spoken_reply"], summary_hi = view["summary"], view.get("summary_hi", "")
                if _COUNT_Q.search(full_text) and kind in _COUNT_VIEWS and view.get("rows"):
                    # "Aaj ke kitne task hain?": the number alone ("today you have 20 tasks."); the split and the first
                    # item are said only when asked for (his rule: what is asked, only that).
                    view["summary"] = draft["spoken_reply"] = _first_clause(draft["spoken_reply"])
                    view["summary_hi"] = summary_hi = _first_clause(summary_hi, hindi=True)
            if view:
                names_private = any(r.get("private") for r in (view.get("rows") or [])) or any(
                    t.get("private") for t in (view.get("timeline") or []))
                focus_items, about = datacards.focus_of(user, view)
                services.remember_last_view(user, view.get("request") or {"kind": kind}, view.get("summary", ""), names_private,
                                            items=focus_items, about=about)
                services.learn_view(user, view.get("kind") or kind)  # the lists he asks for most come first on the home screen
            draft["view"] = view
        if not draft["spoken_reply"]:
            if intent == "query":
                today = ctx["open_items"]["today"]
                overdue = ctx["open_items"]["overdue"]
                if today:
                    firsts = ", ".join(f"{i['title']} {i['due_label']}".strip() for i in today[:3])
                    en = f"{address}, today you have {len(today)} item{'s' if len(today) > 1 else ''}: {firsts}."
                    hi = f"{address_hi}, आज आपके {len(today)} काम हैं: {firsts}।"
                else:
                    en, hi = f"{address}, nothing is scheduled for today.", f"{address_hi}, आज कुछ भी शेड्यूल नहीं है।"
                if overdue:
                    en += f" {len(overdue)} overdue."
                    hi += f" {len(overdue)} लेट हैं।"
                _say(draft, en, hi)
            else:
                _say(draft, f"Sorry {address}, I didn't catch that. Please say it again or type it.",
                     f"माफ़ कीजिए {address_hi}, समझ नहीं आया। फिर से बोलिए या टाइप कर दीजिए।")

    # The people named: what the speaker explains about someone is remembered; a stranger in the speaker's own item
    # is mentioned softly after the save; an item for someone else is never questioned (see _check_people).
    if (draft["action"] in TASK_ACTIONS or draft["action"] == "choose_destination") and not is_reminder:
        _check_people(user, cmd, draft, address, history)
    else:
        _save_contacts(user, cmd, draft)
    if is_reminder:
        draft["title"] = draft["title"] or "Reminder"
        if not (draft["due_date"] and draft["due_time"]) and not draft["needs_clarification"]:
            _ask(draft, f"{address}, when should I remind you?", f"{address_hi}, कब याद दिलाऊँ?")

    if draft["action"] in TASK_ACTIONS and draft["due_date"] and draft["due_time"] and not draft.get("repeat") and not said_now:
        # (A repeating item whose first moment has passed simply starts from its next date; "abhi" is never "passed".)
        when = tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))
        now_local = tu.now_local()
        if when <= now_local and when.date() == now_local.date() and 1 <= when.hour <= 11 and not draft["needs_clarification"]:
            # "10 baje" once 10 in the morning has gone means tonight (his rule, 24 Nov 2026: he meets at night and on
            # video calls too): the same hour in the evening, when that is still ahead. The confirmation then says
            # the evening time ("raat 10 baje"); nothing is ever "already passed" that can still happen today.
            evening = when + timedelta(hours=12)
            if evening > now_local:
                when = evening
                draft["due_time"] = evening.strftime("%H:%M")
                draft["due_label"] = _due_label(draft["due_date"], draft["due_time"])
        if when <= now_local and not draft["needs_clarification"]:
            label, label_hi = tu.fmt_time(when), tu.fmt_time_hi(when)
            _ask(draft, f"{address}, {label} {tu.fmt_day(when.date())} has already passed. Tomorrow at {label}, or a different time?",
                 f"{address_hi}, {tu.fmt_day_hi(when.date())} {label_hi} निकल चुका है। कल {label_hi}, या कोई और समय?")

    if draft["action"] in TASK_ACTIONS:
        if not draft["title"] and not draft["question"]:
            _ask(draft, f"{address}, what should the task say?", f"{address_hi}, टास्क में क्या लिखूँ?")
        elif not draft["title"]:
            draft["needs_clarification"] = True
        pa_name = draft.get("pa_name") or "your PA"
        due_hi = (f"{tu.minutes_phrase_hi(due_in)} में ({tu.fmt_time_hi(exact_at)})" if exact_at
                  else _due_label_hi(draft["due_date"], draft["due_time"]))
        if draft["action"] in ("pa_meeting", "person_meeting"):
            # Always state clearly that the other person will be informed.
            when = f" {draft['due_label']}" if draft["due_label"] else ""
            more_en = more_hi = ""
            if draft["due_date"] and draft["due_time"]:
                prefs = services.get_prefs(user)
                mins = draft["duration_minutes"] or int(prefs.get("meetingMinutes") or services.DEFAULT_MEETING_MINUTES)
                lead = draft["remind_before_minutes"] or services.default_remind_before(Kind.MEETING, priority, prefs)
                more_en, more_hi = f", {tu.minutes_phrase(mins)}", f", {tu.minutes_phrase_hi(mins)} की"
                if lead and (not exact_at or due_in > lead):
                    more_en += f". I'll remind you {tu.minutes_phrase(lead)} before"
                    more_hi += f"। {tu.minutes_phrase_hi(lead)} पहले याद दिला दूँगा"
            _say(draft, f"{address}, meeting with {pa_name}{when}{more_en}. I'll inform {pa_name} too. Shall I save it?",
                 f"{address_hi}, {pa_name} के साथ मीटिंग" + (f" {due_hi}" if due_hi else "") + f"{more_hi}। {pa_name} को भी बता दूँगा। सेव कर दूँ?")
        elif draft["kind"] == Kind.MEETING and draft["action"] in {"private_task", "pa_self_task", "own_task"} and draft["due_date"] \
                and draft["due_time"] and not is_reminder:
            # A meeting: he is told how long it is taken to be and how early he will be reminded, so he can change either.
            prefs = services.get_prefs(user)
            mins = draft["duration_minutes"] or int(prefs.get("meetingMinutes") or services.DEFAULT_MEETING_MINUTES)
            lead = draft["remind_before_minutes"] or services.default_remind_before(Kind.MEETING, priority, prefs)
            told = lead and (not exact_at or due_in > lead)
            lead_en = f" I'll remind you {tu.minutes_phrase(lead)} before." if told else ""
            lead_hi = f" {tu.minutes_phrase_hi(lead)} पहले याद दिला दूँगा।" if told else ""
            _say(draft, f"{address}, {draft['title']}, {draft['due_label']}, {tu.minutes_phrase(mins)}.{lead_en} Shall I save it?",
                 f"{address_hi}, {draft['title']}, {due_hi}, {tu.minutes_phrase_hi(mins)} की।{lead_hi} सेव कर दूँ?")
        elif draft["action"] != "team_delegation" and (not draft["spoken_reply"] or draft["engine"] == "rules" or "?" not in draft["spoken_reply"]):
            # A card that waits for a yes must ASK. A model line that states instead ("Kar diya Sir") would call it done
            # before it is: the server's own question stands in.
            what = {
                "private_task": "Personal task",
                "md_request": f"Task for {services.md_address()}",
                "delegation": f"Assign to {draft['staff']['name']}" if draft["staff"] else "Assign to staff",
                "pa_task": f"Task for {pa_name}",
                "pa_self_task": "Your own task",
                "mg_task": f"Task for {draft.get('mg_name') or 'the manager'}",
                "person_task": f"Task for {pa_name}",
                "own_task": "Your own work",
            }[draft["action"]]
            what_hi = {
                "private_task": "पर्सनल टास्क",
                "md_request": f"{sir_hi} के लिए टास्क",
                "delegation": f"{draft['staff']['name']} को असाइन" if draft["staff"] else "स्टाफ़ को असाइन",
                "pa_task": f"{pa_name} के लिए टास्क",
                "pa_self_task": "आपका अपना टास्क",
                "mg_task": f"{draft.get('mg_name') or 'मैनेजर'} के लिए टास्क",
                "person_task": f"{pa_name} के लिए टास्क",
                "own_task": "आपका अपना काम",
            }[draft["action"]]
            if draft["kind"] == Kind.APPROVAL:
                of = services.md_address() if draft["action"] == "md_request" else pa_name
                of_hi = sir_hi if draft["action"] == "md_request" else pa_name
                what, what_hi = f"Approval from {of}", f"{of_hi} से मंज़ूरी"
            bits = [b for b in (draft["amount_label"], draft["due_label"], draft["repeat_label"],
                                f"{priority.lower()} priority" if priority != "NORMAL" else "") if b]
            bits_hi = [b for b in (draft["amount_label"], due_hi, draft["repeat_label_hi"],
                                   f"{_PRIORITY_HI[priority]} प्रायोरिटी" if priority != "NORMAL" else "") if b]
            steps_en = f" Steps: {', '.join(draft['steps'][:6])}." if draft["steps"] else ""
            _say(draft, f"{address}, {what}: {draft['title']}" + (f", {', '.join(bits)}" if bits else "") + f".{steps_en} Shall I save it?",
                 f"{address_hi}, {what_hi}: {draft['title']}" + (f", {', '.join(bits_hi)}" if bits_hi else "") + f"।{steps_en} सेव कर दूँ?")
        # The staff door is closed or in test mode: said once in the confirmation, not hidden in a warning.
        door = draft.pop("door_note", None)
        if door and draft.get("reply_en") and draft["spoken_reply"] == draft["reply_en"]:
            _say(draft, _insert_notes(draft["reply_en"], [door[0]]), _insert_notes(draft["reply_hi"], [door[1]], hindi=True) if draft["reply_hi"] else "")

    # Does it fit the diary? (clash, free slot, a very full day) — may replace the question above.
    # The same meeting, saved by this person a moment ago (heard twice, or said again because the answer was slow):
    # said so, and not saved or questioned a second time.
    if (draft["action"] in _REPEATABLE and draft["kind"] in (Kind.MEETING, Kind.CALL) and draft["due_date"] and draft["due_time"]
            and draft["title"] and not draft["needs_clarification"] and not is_reminder
            and (_just_saved(user, draft["action"], draft["title"],
                             exact_at or tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"])),
                             draft.get("assignees"))
                 or _already_there(draft["action"], user, draft["title"],
                                   exact_at or tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))))):
        draft["action"], draft["booked"], draft["schedule"] = "answer", True, None
        _say(draft, f"{address}, that is already booked: {draft['title']}, {draft['due_label']}.",
             f"{address_hi}, ये पहले से बुक है: {draft['title']}।")

    if draft["action"] in _SLOT_ACTIONS and not draft["needs_clarification"] and not is_reminder and not draft.get("swap") \
            and not draft.pop("_advised", False):
        _advise_schedule(user, draft, address)

    if is_reminder and draft["action"] in {"private_task", "pa_self_task", "own_task"} and not draft["needs_clarification"] \
            and _just_saved(user, draft["action"], draft["title"],
                            exact_at or tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))):
        draft["action"], draft["reminder_saved"] = "answer", True
        _say(draft, f"{address}, that reminder is already set.", f"{address_hi}, ये रिमाइंडर पहले से लगा है।")
    if is_reminder and draft["action"] in {"private_task", "pa_self_task", "own_task"} and not draft["needs_clarification"]:
        when = exact_at or tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))
        data = {"title": draft["title"], "notes": draft["notes"], "kind": Kind.TASK, "priority": priority, "due_at": when,
                "due_date": tu.to_local(when).date(), "due_time": tu.to_local(when).time(), "announcement": "", "reminder": True}
        try:
            if draft["action"] == "private_task":
                services.create_private_task(user, data, source=PrivateTask.Source.VOICE)
            else:
                services.create_own_task(user, {**data, "description": full_text})
            draft["action"], draft["reminder_saved"] = "answer", True
            thing = "" if draft["title"] == "Reminder" else f": {draft['title']}"
            if exact_at:
                _say(draft, f"I'll remind you in {tu.minutes_phrase(due_in)}{thing}.",
                     f"{tu.minutes_phrase_hi(due_in)} में याद दिला दूँगा{thing}।")
            else:
                _say(draft, f"I'll remind you {_due_label(draft['due_date'], draft['due_time'])}{thing}.",
                     f"{_due_label_hi(draft['due_date'], draft['due_time'])} याद दिला दूँगा{thing}।")
        except services.ServiceError as exc:
            draft["action"] = "answer"
            _say(draft, f"Sorry {address}, I could not set that reminder: {exc.message}",
                 f"माफ़ कीजिए {address_hi}, रिमाइंडर नहीं लग पाया।")

    # A meeting or call of his own that he gave completely (a day and a time) and that nothing stands against (the
    # person is known, the time is ahead, the diary is free): booked here and now and told, not asked "shall I save
    # it?". Anything unclear is still asked first; a list of several things still takes its one yes; and a rough
    # reading (the AI could not be reached) never saves by itself.
    sched_now = draft.get("schedule") or {}
    wants_push = str(cmd.get("setting_value") or "").strip().lower() == "push"
    if (wants_push and draft["action"] in _BOOKABLE and isinstance(sched_now.get("options"), dict)
            and sched_now["options"].get("push") and draft["engine"] == "ai" and not cmd.get("_sub")):
        # "4 baje Sharma ji ke saath, priority hai, baaki sab reschedule kar do": no question, it is done in one go.
        lines = _book_and_push(user, draft, {**draft, "transcript": full_text}, sched_now["options"]["push"], address)
        if lines is not None:
            _after_card(user, draft, {k: v for k, v in draft.items() if k != "batch"}, address, *lines)
        sched_now = {}
    bookable = (draft["action"] in _BOOKABLE and draft["kind"] in (Kind.MEETING, Kind.CALL)
                and draft["due_date"] and draft["due_time"] and draft["title"] and not is_reminder
                and not draft["needs_clarification"] and not sched_now.get("question") and not sched_now.get("clashes")
                and draft["engine"] == "ai" and not cmd.get("_sub") and not cmd.get("more_items"))
    if bookable:
        when = exact_at or tu.combine_local(date.fromisoformat(draft["due_date"]), time.fromisoformat(draft["due_time"]))
        prefs_now = services.get_prefs(user)
        mins = draft["duration_minutes"] or int(prefs_now.get("meetingMinutes") or services.DEFAULT_MEETING_MINUTES)
        lead = draft["remind_before_minutes"] or services.default_remind_before(draft["kind"], priority, prefs_now)
        try:
            action = draft["action"]
            booked = _book_now(user, {**draft, "kind": draft["kind"], "priority": priority, "due_at": exact_at.isoformat() if exact_at else "",
                                      "duration_minutes": mins, "due_date": tu.to_local(when).date().isoformat(),
                                      "due_time": tu.to_local(when).strftime("%H:%M")}, full_text)
            from . import actions  # noqa: PLC0415 — actions imports this module
            actions.remember_done(user, booked.get("refs") or [], draft["title"])
            draft["action"], draft["booked"], draft["undo"] = "answer", True, bool(booked.get("refs"))
            pa_name = draft.get("pa_name") or "your PA"
            when_en = draft["due_label"] or _due_label(draft["due_date"], draft["due_time"])
            when_hi = (f"{tu.minutes_phrase_hi(due_in)} में ({tu.fmt_time_hi(exact_at)})" if exact_at
                       else _due_label_hi(draft["due_date"], draft["due_time"]))
            told = lead and (not exact_at or due_in > lead)
            en = f"Booked: {draft['title']}, {when_en}, {tu.minutes_phrase(mins)}."
            hi = f"बुक हो गई: {draft['title']}, {when_hi}, {tu.minutes_phrase_hi(mins)} की।"
            if told:
                en += f" I'll remind you {tu.minutes_phrase(lead)} before."
                hi += f" {tu.minutes_phrase_hi(lead)} पहले याद दिला दूँगा।"
            if action in ("pa_meeting", "person_meeting"):
                en += f" {pa_name} has been told to come."
                hi += f" {pa_name} को आने के लिए बोल दिया है।"
            for note in sched_now.get("notes") or []:
                en += f" {note}"
            for note in sched_now.get("notes_hi") or []:
                hi += f" {note}"
            draft["schedule"] = None
            _say(draft, en, hi)
        except services.ServiceError as exc:
            draft["action"], draft["schedule"] = "answer", None
            _say(draft, f"Sorry {address}, I could not book that: {exc.message}", f"माफ़ कीजिए {address_hi}, बुक नहीं हो पाई।")

    if draft["needs_clarification"] and draft["question"]:
        draft["spoken_reply"] = draft["question"]

    # Voice text, when the reply language is Hindi: a server-built question or answer has its own Devanagari twin;
    # the model's Devanagari version is used only when the final reply is still the model's own sentence.
    hindi = (cmd.get("spoken_reply_hi") or "").strip()
    sched = draft.get("schedule") or {}
    model_reply = (cmd.get("spoken_reply") or "").strip()
    base_reply = sched.get("base_reply", draft["spoken_reply"]) if sched.get("notes_hi") and not sched.get("question") else draft["spoken_reply"]
    if draft["reply_language"] == "hi" and draft["needs_clarification"] and draft.get("question_hi") \
            and draft["spoken_reply"] == draft["question"]:
        draft["speak_text"], draft["speak_lang"] = draft["question_hi"], "hi"
    elif draft["reply_language"] == "hi" and summary_hi and draft["spoken_reply"] == (draft.get("view") or {}).get("summary"):
        draft["speak_text"], draft["speak_lang"] = summary_hi, "hi"  # the server-written answer, in Hindi
    elif draft["reply_language"] == "hi" and sched.get("question_hi"):
        draft["speak_text"], draft["speak_lang"] = sched["question_hi"], "hi"
    elif draft["reply_language"] == "hi" and hindi and _DEVANAGARI.search(hindi) and base_reply == model_reply:
        draft["speak_text"], draft["speak_lang"] = _insert_notes(hindi, sched.get("notes_hi") or [], hindi=True), "hi"
    elif draft["reply_language"] == "hi" and draft["reply_hi"] and base_reply == draft["reply_en"]:
        draft["speak_text"], draft["speak_lang"] = _insert_notes(draft["reply_hi"], sched.get("notes_hi") or [], hindi=True), "hi"
    else:
        draft["speak_text"], draft["speak_lang"] = draft["spoken_reply"], "en"
    done_hi = (cmd.get("done_reply_hi") or "").strip()
    if draft["done_reply"]:
        use_hi = draft["reply_language"] == "hi" and bool(_DEVANAGARI.search(done_hi))
        draft["done_speak"], draft["done_lang"] = (done_hi, "hi") if use_hi else (draft["done_reply"], "en")
    # Fixed Hindi lines for the two short replies the model sometimes writes without a Devanagari version.
    if draft["reply_language"] == "hi" and draft["speak_lang"] != "hi":
        if draft["action"] == "ask":
            draft["speak_text"], draft["speak_lang"] = f"एक सेकंड {address_hi}, देख रहा हूँ।", "hi"
        elif draft["action"] == "end":
            draft["speak_text"], draft["speak_lang"] = f"ठीक है {address_hi}। जब भी ज़रूरत हो, बस हेलो जार्विस बोलिए।", "hi"
    _mention_unknown_people(draft)
    return draft
