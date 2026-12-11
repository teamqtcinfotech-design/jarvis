"""What JARVIS adds after a day's list (11 Dec 2026, his ask: "if I ask my schedule for today, after telling it, tell
me if I am free at any time and give suggestions; if I am not free, say nothing about it, simply what was asked; and
also other suggestions that help, from the schedule, the time and the staff's tasks — 'Sir, ye kaam pending hai, ispe
dhyan dena zaroori hai'").

Two short lines at most, read from the facts the list itself was read from (no model call, no lookup of its own):

1. Free time: a free window of at least MIN_FREE minutes left that day (today: the next one from now; another day:
   the longest), with the one pending thing that fits in it. No such window = not a word about free time.
2. Attention (today only): the one thing that most needs him — his own urgent or high-priority late work, else a
   staff member's late work worth checking with them, else his own oldest late work, else requests waiting for his
   OK. A meeting that has passed is not "pending work" and is never named here.

The same attention line is not said again within REPEAT_SECONDS: asked again, the next most pressing thing is named,
so a second "aaj ka schedule" is never a copy of the first.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time

from django.core.cache import cache

from . import scheduling
from . import timeutils as tu
from .models import PRIORITY_RANK, Status

MIN_FREE = 30                 # minutes: a shorter gap is not free time worth naming
REPEAT_SECONDS = 3 * 60 * 60  # an attention line, once said, rests this long
_CLOSED = (Status.COMPLETED, Status.CANCELLED)
_MEETINGS = ("MEETING", "CALL")


@dataclass
class Tip:
    en: str
    hi: str
    keys: list[str] = field(default_factory=list)  # what was named, so it is not named again too soon (remember())


def _at(day: date, hhmm: str) -> datetime:
    h, m = hhmm.split(":")
    return tu.combine_local(day, time(int(h), int(m)))


def _due_day(item: dict) -> date | None:
    when = item.get("scheduled_start") or item.get("due_at")
    if when:
        return tu.to_local(datetime.fromisoformat(when)).date()
    if item.get("due_date"):
        return date.fromisoformat(item["due_date"])
    return None


def _timed(item: dict) -> bool:
    return bool(item.get("scheduled_start") or item.get("due_at"))


def _order(item: dict) -> tuple:
    """The most pressing first: priority, then the oldest due day."""
    return (PRIORITY_RANK.get(item.get("priority") or "NORMAL", 9), _due_day(item) or date.max)


def _key(user, name: str) -> str:
    return f"jarvis:suggested:{user.pk}:{name}"


def _said_lately(user, name: str) -> bool:
    return cache.get(_key(user, name)) is not None


def remember(user, tip: Tip | None) -> None:
    """The lines of this tip were said: their items rest for REPEAT_SECONDS."""
    if tip and tip.keys:
        cache.set_many({_key(user, k): 1 for k in tip.keys}, REPEAT_SECONDS)


# ------------------------------------------------------------------ 1. free time, and what fits in it
def _window(f, day: date, facts: dict) -> dict | None:
    if facts.get("off_day"):
        return None
    free = [w for w in facts.get("free") or [] if int(w.get("minutes") or 0) >= MIN_FREE]
    if not free:
        return None
    return free[0] if day == f.today else max(free, key=lambda w: int(w["minutes"]))


def _fits(f, day: date, minutes: int) -> dict | None:
    """The one pending thing worth doing in a free window: his own late work first (the most pressing), then that
    day's work without a time; meetings and calls have their own times and are never "fitted"."""
    late = sorted((i for i in f.dash.get("overdue") or [] if f.keep(i) and i["kind"] not in _MEETINGS and i["status"] not in _CLOSED),
                  key=_order)
    untimed = sorted((i for i in f.own() if i["kind"] not in _MEETINGS and not _timed(i) and not i.get("overdue")
                      and _due_day(i) == day), key=_order)
    for item in late + untimed:
        if scheduling.minutes_for(item["kind"], item.get("estimated_minutes")) <= minutes:
            return item
    return None


def _free_line(f, day: date, facts: dict) -> tuple[str, str, dict | None] | None:
    w = _window(f, day, facts)
    if w is None:
        return None
    start, end = _at(day, w["from"]), _at(day, w["to"])
    item = _fits(f, day, int(w["minutes"]))
    if day == f.today and w["from"] == f.now.strftime("%H:%M"):
        en, hi = f"You're free now until {tu.fmt_time(end)}", f"अभी {tu.fmt_time_hi(end)} तक आप फ्री हैं"
    elif day == f.today:
        en, hi = f"You're free {tu.fmt_time(start)} to {tu.fmt_time(end)}", f"{tu.fmt_time_hi(start)} से {tu.fmt_time_hi(end)} तक आप फ्री हैं"
    else:
        # The list before this line already named the day: "कल" again reads well, a full "सोमवार 14 दिसंबर" again does not.
        tomorrow = (day - f.today).days == 1
        en = f"{'Tomorrow' if tomorrow else day.strftime('%A')} you're free {tu.fmt_time(start)} to {tu.fmt_time(end)}"
        hi = f"{'कल' if tomorrow else 'उस दिन'} {tu.fmt_time_hi(start)} से {tu.fmt_time_hi(end)} तक आप फ्री हैं"
    if item:
        return f"{en}, a good time for {item['title']}.", f"{hi}, उसमें {item['title']} कर सकते हैं।", item
    return f"{en}.", f"{hi}।", None


# ------------------------------------------------------------------ 2. the one thing that needs him (today only)
def _late_by(f, item: dict) -> int:
    d = _due_day(item)
    return max(0, (f.today - d).days) if d else 0


def _own_line(f, item: dict) -> tuple[str, str]:
    n, title = _late_by(f, item), item["title"]
    if n == 0:
        return f"{title} is past its time; it needs your attention.", f"{title} का समय निकल चुका है, इस पर ध्यान देना ज़रूरी है।"
    if n == 1:
        return f"{title} has been pending since yesterday; it needs your attention.", f"{title} कल से pending है, इस पर ध्यान देना ज़रूरी है।"
    return f"{title} has been pending for {n} days; it needs your attention.", f"{title} {n} दिन से pending है, इस पर ध्यान देना ज़रूरी है।"


def _staff_line(f, item: dict) -> tuple[str, str]:
    n, title, who = _late_by(f, item), item["title"], item["assignee"]["staff_name"]
    if n == 0:
        late_en, late_hi = "is late today", "आज late हो गया है"
    elif n == 1:
        late_en, late_hi = "has been late since yesterday", "कल से late है"
    else:
        late_en, late_hi = f"is {n} days late", f"{n} दिन से late है"
    return (f"{who}'s {title} {late_en}; worth checking with them.",
            f"{who} का काम {title} {late_hi}, उनसे एक बार पूछ लेना सही रहेगा।")


def _attention(f, named: set[str]) -> tuple[str, str, str] | None:
    own = sorted((i for i in f.dash.get("overdue") or [] if f.keep(i) and i["kind"] != "MEETING" and i["status"] not in _CLOSED),
                 key=_order)
    pressing = [i for i in own if i.get("priority") in ("URGENT", "HIGH")]
    seen, staff = set(), []
    for i in list(f.dash.get("delegated") or []) + list(f.dash.get("given_tasks") or []):
        if i.get("overdue") and i["status"] not in _CLOSED and (i.get("assignee") or {}).get("staff_name") and i["id"] not in seen:
            seen.add(i["id"])
            staff.append(i)
    staff.sort(key=_order)
    for kind, pool, line in (("own", pressing, _own_line), ("staff", staff, _staff_line), ("own", own, _own_line)):
        for item in pool:
            name = f"{kind}:{item['id']}"
            if str(item["id"]) in named or _said_lately(f.user, name):
                continue
            en, hi = line(f, item)
            return en, hi, name
    if f.user.is_md:
        waiting = [r for r in f.dash.get("requests") or [] if r.get("state") == "PENDING"]
        name = f"requests:{len(waiting)}"
        if waiting and not _said_lately(f.user, name):
            n = len(waiting)
            return (f"{n} request{'s' if n != 1 else ''} waiting for your OK.",
                    f"{n} रिक्वेस्ट आपकी मंज़ूरी का इंतज़ार कर रही {'हैं' if n != 1 else 'है'}।", name)
    return None


# ------------------------------------------------------------------ the lines
def for_day(f, day: date, facts: dict) -> Tip | None:
    """The lines to add after the list of `day` (facts: that day's block from ask._diary, read from the same `f`), or
    None. Nothing is remembered here: the caller calls remember() once the lines are actually said."""
    if day < f.today:
        return None
    parts_en, parts_hi, keys, named = [], [], [], set()
    free = _free_line(f, day, facts)
    if free:
        parts_en.append(free[0])
        parts_hi.append(free[1])
        if free[2]:
            named.add(str(free[2]["id"]))
    if day == f.today:
        need = _attention(f, named)
        if need:
            parts_en.append(need[0])
            parts_hi.append(need[1])
            keys.append(need[2])
    if not parts_en:
        return None
    return Tip(" ".join(parts_en), " ".join(parts_hi), keys)
