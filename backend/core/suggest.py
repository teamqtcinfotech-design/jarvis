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

Offers (12 Dec 2026, his ask: "every time at the end of the Jarvis response it should give suggestions, proper
professional — 'आप अभी इतने बजे तक फ्री हैं, आप ये काम कर सकते हैं, अगर आप कहें तो क्या मैं ये आपके लिए आज शेड्यूल
कर दूँ' — and listen properly; make it bulletproof"): a suggestion ends with ONE question that a yes carries out.

- fit:   his own pending work that fits the free time -> "आप कहें तो इसे आज सवा 3 बजे के लिए शेड्यूल कर दूँ?"; a yes
         puts it at that time (the slot checked again first: taken meanwhile = nothing done, said so).
- nudge: a team member's late work (a JARVIS account, so a message reaches them) -> "उन्हें reminder भेज दूँ?"; a yes
         sends them a message from him.

Where: after a day's list, a free-time question, his pending, his next meeting, a count (that day); after someone's
work (a nudge for them); after a change was made (a meeting set, work given, a reminder saved: today's offer). Never
after small talk, a no, an error, or an answer that already asks something. One offer per answer at most.

The question is kept as the brain's own open question (PendingAsk, kind confirm, plan["offer"]): "haan / kar do / ठीक
है" next is read by code (core/lanes.py _offer_answer) and carried out exactly once; "nahi" drops it and that thing is
not offered again that day; anything else lets it lapse quietly, and it lapses by itself after OFFER_SECONDS. A yes
with more words ("haan, par 4 baje") goes to the brain with the question in front of it (its answer_asked runs the
same plan, act._WRITES["offer"]). No nagging: the same thing is not offered again within REPEAT_SECONDS, and two noes
in a row quiet all offers for QUIET_SECONDS.
"""
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from . import scheduling
from . import timeutils as tu
from .models import PRIORITY_RANK, PendingAsk, Status

log = logging.getLogger("jarvis.suggest")

MIN_FREE = 30                 # minutes: a shorter gap is not free time worth naming
REPEAT_SECONDS = 3 * 60 * 60  # an attention line (or an offer), once said, rests this long
OFFER_SECONDS = 120           # an offer not answered within this long lapses
QUIET_SECONDS = 30 * 60       # two noes in a row: no offers for this long
NOS_FOR_QUIET = 2
_CLOSED = (Status.COMPLETED, Status.CANCELLED)
_MEETINGS = ("MEETING", "CALL")

# The offers handed to the brain with a day's diary in this turn (core/ask.py diary_for_brain): the one it actually
# says is kept as the open question (after()). Set fresh by assistant.build_draft for every sentence.
HANDED: ContextVar[list | None] = ContextVar("jarvis_offers_handed", default=None)


def enabled() -> bool:
    return bool(getattr(settings, "JARVIS_OFFERS", True))


@dataclass
class Offer:
    kind: str       # "fit" | "nudge"
    key: str        # "fit:<id>" / "nudge:<id>": rests once offered, the rest of the day once declined
    lead_en: str    # the line before the question: the free time and what fits / the late work
    lead_hi: str
    ask_en: str     # the question a yes answers
    ask_hi: str
    plan: dict      # what a yes does (carry_out)
    short_en: str = ""  # the lead without the window, for an answer that already said the window
    short_hi: str = ""
    until_hi: str = ""  # the window's end as said ("4 बजे"), to know the answer already said it
    until_en: str = ""


@dataclass
class Tip:
    en: str
    hi: str
    keys: list[str] = field(default_factory=list)  # what was named, so it is not named again too soon (remember())
    offer: Offer | None = None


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


def _late_words(n: int) -> tuple[str, str]:
    if n == 0:
        return "is late today", "आज late हो गया है"
    if n == 1:
        return "has been late since yesterday", "कल से late है"
    return f"is {n} days late", f"{n} दिन से late है"


def _staff_line(f, item: dict) -> tuple[str, str]:
    title, who = item["title"], item["assignee"]["staff_name"]
    late_en, late_hi = _late_words(_late_by(f, item))
    return (f"{who}'s {title} {late_en}; worth checking with them.",
            f"{who} का काम {title} {late_hi}, उनसे एक बार पूछ लेना सही रहेगा।")


def _late_staff(f) -> list[dict]:
    """Work he gave others that is late and still open, the most pressing first."""
    seen, staff = set(), []
    for i in list(f.dash.get("delegated") or []) + list(f.dash.get("given_tasks") or []):
        if i.get("overdue") and i["status"] not in _CLOSED and (i.get("assignee") or {}).get("staff_name") and i["id"] not in seen:
            seen.add(i["id"])
            staff.append(i)
    staff.sort(key=_order)
    return staff


def _attention(f, named: set[str]) -> tuple[str, str, str, dict | None] | None:
    own = sorted((i for i in f.dash.get("overdue") or [] if f.keep(i) and i["kind"] != "MEETING" and i["status"] not in _CLOSED),
                 key=_order)
    pressing = [i for i in own if i.get("priority") in ("URGENT", "HIGH")]
    for kind, pool, line in (("own", pressing, _own_line), ("staff", _late_staff(f), _staff_line), ("own", own, _own_line)):
        for item in pool:
            name = f"{kind}:{item['id']}"
            if str(item["id"]) in named or _said_lately(f.user, name):
                continue
            en, hi = line(f, item)
            return en, hi, name, item
    if f.user.is_md:
        waiting = [r for r in f.dash.get("requests") or [] if r.get("state") == "PENDING"]
        name = f"requests:{len(waiting)}"
        if waiting and not _said_lately(f.user, name):
            n = len(waiting)
            return (f"{n} request{'s' if n != 1 else ''} waiting for your OK.",
                    f"{n} रिक्वेस्ट आपकी मंज़ूरी का इंतज़ार कर रही {'हैं' if n != 1 else 'है'}।", name, None)
    return None


# ------------------------------------------------------------------ 3. the offer a yes carries out
def _quiet_key(user) -> str:
    return f"jarvis:offers:quiet:{user.pk}"


def _nos_key(user) -> str:
    return f"jarvis:offers:nos:{user.pk}"


def quiet(user) -> bool:
    """Two noes in a row a moment ago, or he made JARVIS silent: no offers for a while."""
    return cache.get(_quiet_key(user)) is not None or silenced(user)


def silenced(user) -> bool:
    """He made JARVIS silent ("notification band karo", the floating button; 15 Dec 2026): no suggestions at all, not
    even the free-time line after a day's list."""
    from . import services  # noqa: PLC0415

    try:
        return user is not None and services.alerts_silent(services.get_prefs(user))
    except Exception:  # noqa: BLE001 — the suggestion question must never break an answer
        return False


def _mine(f, item: dict) -> bool:
    """His own work (never a staff member's, never a colleague's): only that is put into his free time."""
    a = item.get("assignee") or {}
    uid = a.get("user_id")
    if a.get("staff_id") or (a.get("staff_name") and uid is None):
        return False
    return uid is None or uid == getattr(f.user, "pk", None)


def _slot(f, day: date, w: dict, minutes: int) -> datetime | None:
    """When in the window the work would go: its start (today, not before five minutes from now), on a quarter hour,
    with the whole length inside the window; None when it no longer fits."""
    start, end = _at(day, w["from"]), _at(day, w["to"])
    if day == f.today:
        start = max(start, f.now + timedelta(minutes=5))
    start = start.replace(second=0, microsecond=0)
    start += timedelta(minutes=(-start.minute) % 15)
    return start if start + timedelta(minutes=minutes) <= end else None


def _day_words(f, day: date) -> tuple[str, str]:
    if day == f.today:
        return "today", "आज"
    if (day - f.today).days == 1:
        return "tomorrow", "कल"
    return f"on {day.strftime('%A')}", "उस दिन"


def _fit_offer(f, day: date, facts: dict) -> Offer | None:
    w = _window(f, day, facts)
    if w is None:
        return None
    item = _fits(f, day, int(w["minutes"]))
    if item is None or not _mine(f, item) or _said_lately(f.user, f"fit:{item['id']}"):
        return None
    minutes = scheduling.minutes_for(item["kind"], item.get("estimated_minutes"))
    slot = _slot(f, day, w, minutes)
    line = _free_line(f, day, facts)
    if slot is None or line is None:
        return None
    day_en, day_hi = _day_words(f, day)
    title = str(item["title"])
    end = _at(day, w["to"])
    return Offer(kind="fit", key=f"fit:{item['id']}", lead_en=line[0], lead_hi=line[1],
                 ask_en=f"Shall I schedule it for {tu.fmt_time(slot)} {day_en}?",
                 ask_hi=f"आप कहें तो इसे {day_hi} {tu.fmt_time_hi(slot)} के लिए शेड्यूल कर दूँ?",
                 short_en=f"That's a good time for {title}.", short_hi=f"उसमें {title} कर सकते हैं।",
                 until_en=tu.fmt_time(end), until_hi=tu.fmt_time_hi(end),
                 plan={"kind": "fit", "id": str(item["id"]), "title": title[:80], "date": day.isoformat(),
                       "time": slot.strftime("%H:%M"), "minutes": minutes, "version": item.get("version")})


def _nudge_offer(f, item: dict | None) -> Offer | None:
    """A reminder to the one whose work is late: only for a JARVIS account (a message reaches them), never his own."""
    a = (item or {}).get("assignee") or {}
    uid, who = a.get("user_id"), a.get("staff_name")
    if not item or not uid or not who or a.get("staff_id") or uid == getattr(f.user, "pk", None) or item.get("scope") == "private":
        return None
    if _said_lately(f.user, f"nudge:{item['id']}"):
        return None
    title = str(item["title"])
    late_en, late_hi = _late_words(_late_by(f, item))
    return Offer(kind="nudge", key=f"nudge:{item['id']}", lead_en=f"{who}'s {title} {late_en}.", lead_hi=f"{who} का काम {title} {late_hi}।",
                 ask_en="Shall I send them a reminder?", ask_hi="आप कहें तो उन्हें reminder भेज दूँ?",
                 plan={"kind": "nudge", "id": str(item["id"]), "to": uid, "who": str(who)[:60], "title": title[:80]})


# ------------------------------------------------------------------ the lines
def for_day(f, day: date, facts: dict, offers: bool = False) -> Tip | None:
    """The lines to add after the list of `day` (facts: that day's block from ask._diary, read from the same `f`), or
    None. With `offers`, the lines end in one question a yes carries out (the work that fits, put in the free time;
    else a reminder to the team member whose work is late), the question last so "haan" next answers it. Nothing is
    remembered here: the caller calls remember() and keep_offer() once the lines are actually said."""
    if day < f.today or silenced(f.user):
        return None
    free = _free_line(f, day, facts)
    named = {str(free[2]["id"])} if free and free[2] else set()
    need = _attention(f, named) if day == f.today else None
    offer = None
    if offers and enabled() and not quiet(f.user):
        offer = _fit_offer(f, day, facts)
        if offer is None and need and need[2].startswith("staff:"):
            offer = _nudge_offer(f, need[3])
    keys = [need[2]] if need else []
    if offer is not None and offer.kind == "fit":
        lines = ([need[:2]] if need else []) + [(offer.lead_en, offer.lead_hi), (offer.ask_en, offer.ask_hi)]
    elif offer is not None:
        lines = ([free[:2]] if free else []) + [(offer.lead_en, offer.lead_hi), (offer.ask_en, offer.ask_hi)]
    else:
        lines = ([free[:2]] if free else []) + ([need[:2]] if need else [])
    if not lines:
        return None
    return Tip(" ".join(x[0] for x in lines), " ".join(x[1] for x in lines), keys, offer)


def offer_tip(f, day: date, facts: dict, short_if: str = "", person: str = "", staff_only: bool = False) -> Tip | None:
    """One offer, alone, for the end of any other work answer: the work that fits the free time of `day` (its window
    said again, unless `short_if` — the answer itself — already said when it ends), else today a team member's late
    work. `person`: the answer was about one person — only a reminder to them. `staff_only`: about the staff — only a
    reminder. None when there is nothing worth offering."""
    if not enabled() or quiet(f.user) or day < f.today:
        return None
    offer = None
    if not person and not staff_only:
        offer = _fit_offer(f, day, facts)
    if offer is None and day == f.today:
        low = " ".join((person or "").lower().split())
        for item in _late_staff(f):
            who = str((item.get("assignee") or {}).get("staff_name") or "").lower()
            if low and not (who == low or who.startswith(low + " ") or low.startswith(who + " ") or low == who.split(" ")[0]):
                continue
            offer = _nudge_offer(f, item)
            if offer is not None:
                break
    if offer is None:
        return None
    lead_en, lead_hi = offer.lead_en, offer.lead_hi
    if offer.kind == "fit" and short_if and (offer.until_hi in short_if or offer.until_en in short_if):
        lead_en, lead_hi = offer.short_en, offer.short_hi
    keys = [f"staff:{offer.plan['id']}"] if offer.kind == "nudge" else []
    return Tip(f"{lead_en} {offer.ask_en}", f"{lead_hi} {offer.ask_hi}", keys, offer)


def hand(tip: Tip | None) -> None:
    """A day's lines with an offer, given to the brain: kept for after() to see whether the brain said it."""
    handed = HANDED.get()
    if tip is not None and tip.offer is not None and handed is not None:
        handed.append(tip)


# ------------------------------------------------------------------ keeping the question, and its answer
def keep_offer(user, offer: Offer, spoken: str) -> PendingAsk:
    """The offer was said: it becomes his open question (one at a time: an older one is superseded), lapsing after
    OFFER_SECONDS, and the same thing is not offered again within REPEAT_SECONDS."""
    from . import act  # noqa: PLC0415 — act builds on this module's neighbours

    plan = {"offer": offer.kind, "key": offer.key, "then": {"tool": "offer", "args": dict(offer.plan)},
            "versions": ({offer.plan["id"]: int(offer.plan["version"])} if offer.kind == "fit" and offer.plan.get("version") is not None else {})}
    with transaction.atomic():
        for old in PendingAsk.objects.select_for_update().filter(user=user, status=PendingAsk.Status.OPEN):
            act._close_ask(old, PendingAsk.Status.SUPERSEDED)  # noqa: SLF001
        row = PendingAsk.objects.create(user=user, kind=PendingAsk.Kind.CONFIRM, spoken=" ".join(spoken.split())[-600:], options=[],
                                        plan=plan, expires_at=tu.now_local() + timedelta(seconds=OFFER_SECONDS))
    cache.set(_key(user, offer.key), 1, REPEAT_SECONDS)
    log.info("offer kept for %s: %s %s", user.pk, offer.kind, offer.plan.get("title"))
    return row


def is_offer(row: PendingAsk | None) -> bool:
    return row is not None and row.kind == PendingAsk.Kind.CONFIRM and bool((row.plan or {}).get("offer"))


def _to_midnight() -> int:
    now = tu.now_local()
    end = tu.combine_local(now.date() + timedelta(days=1), time(0, 0))
    return max(60, int((end - now).total_seconds()))


def answered(user, plan: dict, yes: bool) -> None:
    """A yes clears the run of noes. A no: that thing is not offered again today, and the second no in a row quiets
    every offer for QUIET_SECONDS."""
    if yes:
        cache.delete(_nos_key(user))
        return
    key = str((plan or {}).get("key") or "")
    if key:
        cache.set(_key(user, key), 1, max(REPEAT_SECONDS, _to_midnight()))
    nos = int(cache.get(_nos_key(user)) or 0) + 1
    if nos >= NOS_FOR_QUIET:
        cache.set(_quiet_key(user), 1, QUIET_SECONDS)
        cache.delete(_nos_key(user))
    else:
        cache.set(_nos_key(user), nos, 24 * 60 * 60)


def carry_out(t, a: dict) -> dict:
    """What a yes to an offer does, from its stored plan (the lane's yes and the brain's answer_asked alike): checked
    again first — the work still open and unchanged, the time still free and not past — then done once."""
    kind = str((a or {}).get("kind") or "")
    if kind == "fit":
        return _do_fit(t, a)
    if kind == "nudge":
        return _do_nudge(t, a)
    return {"error": "no such offer"}


def _do_fit(t, a: dict) -> dict:
    from . import act, services  # noqa: PLC0415 — both build on this module's neighbours

    sid, title = str(a.get("id") or ""), str(a.get("title") or "it")
    item = t.item(sid)
    if item is None or item.get("status") in _CLOSED:
        return {"error": "gone", "said": f"{title} is no longer open, so I left it.", "said_hi": f"{title} अब खुला नहीं है, इसलिए कुछ नहीं किया।"}
    if a.get("version") is not None and item.get("version") is not None and int(item["version"]) != int(a["version"]):
        return {"error": "changed", "said": f"{title} changed meanwhile, so I did nothing.", "said_hi": f"{title} में इस बीच बदलाव हुआ है, इसलिए कुछ नहीं किया।"}
    try:
        start = tu.combine_local(date.fromisoformat(str(a.get("date"))), time.fromisoformat(str(a.get("time"))))
        minutes = int(a.get("minutes") or 0) or scheduling.minutes_for(item.get("kind") or "TASK", item.get("estimated_minutes"))
    except (TypeError, ValueError):
        return {"error": "the offer has no time"}
    if start <= tu.now_local():
        return {"error": "passed", "said": f"{tu.fmt_time(start)} has passed, so I left {title} as it was.",
                "said_hi": f"{tu.fmt_time_hi(start)} निकल चुका है, इसलिए {title} जैसा था वैसा रहने दिया।"}
    busy = scheduling.clashes(t.user, start, start + timedelta(minutes=minutes), services.get_prefs(t.user), [sid])
    if busy:
        other = str(busy[0].get("title") or busy[0].get("label") or "something else")
        return {"error": "taken", "said": f"{other} is at {tu.fmt_time(start)} now, so I left {title} as it was.",
                "said_hi": f"{tu.fmt_time_hi(start)} पर अब {other} है, इसलिए {title} जैसा था वैसा रहने दिया।"}
    if item.get("version") is not None:
        t.shown[sid] = int(item["version"])  # checked just now: the brain's tool takes it as seen at this version
    out = act._move_item(t, {"id": sid, "date": start.date().isoformat(), "time": start.strftime("%H:%M")})  # noqa: SLF001
    if out.get("done") is True:
        out["said"] = f"Done: {title}, {out.get('when') or tu.fmt_time(start)}."
        out["said_hi"] = f"हो गया: {title}, {out.get('when_hi') or tu.fmt_time_hi(start)}।"
    return out


def _do_nudge(t, a: dict) -> dict:
    from . import lang as lang_mod  # noqa: PLC0415
    from . import services  # noqa: PLC0415
    from .models import SharedTask, User  # noqa: PLC0415

    title, who = str(a.get("title") or "the work"), str(a.get("who") or "")
    task = SharedTask.objects.filter(pk=str(a.get("id") or "")).first() if a.get("id") else None
    person = User.objects.filter(pk=a.get("to"), is_active=True).first() if a.get("to") else None
    if task is None or person is None or task.assignee_user_id != person.pk or task.status in _CLOSED:
        return {"error": "gone", "said": f"{title} is no longer open, so I sent nothing.", "said_hi": f"{title} अब खुला नहीं है, इसलिए कुछ नहीं भेजा।"}
    hindi = lang_mod.lang_for(t.user, t.text) == "hi"
    text = (f"{task.title} अभी pending है, कृपया इसे जल्दी पूरा कर दीजिए।" if hindi else f"{task.title} is still pending; please finish it soon.")
    try:
        services.send_message_to(t.user, [person], text)
    except services.ServiceError as err:
        return {"error": err.message}
    t.writes += 1
    t.label = t.label or f"Reminder to {who or person.spoken_name}"
    who = who or person.spoken_name
    return {"done": True, "said": f"Done, {who} has been reminded.", "said_hi": f"हो गया, {who} को reminder भेज दिया।"}


# ------------------------------------------------------------------ the end of an answer
_MARKS = re.compile(r"[\s,.!?।？:;—-]+")


def _plain(s: str) -> str:
    return _MARKS.sub(" ", (s or "").lower()).strip()


def _said(tip: Tip, line: str) -> bool:
    """The brain said the offer it was handed (as given; or at least asked about that very thing)."""
    o, words = tip.offer, _plain(line)
    if o is None or not words:
        return False
    if _plain(o.ask_hi) in words or _plain(o.ask_en) in words:
        return True
    low = line.lower()
    asked = line.rstrip().endswith(("?", "？"))
    return asked and str(o.plan.get("title") or "").lower() in low and any(w in low for w in ("शेड्यूल", "schedule", "reminder", "रिमाइंडर"))


def _append(draft: dict, tip: Tip) -> None:
    en, hi = str(draft.get("reply_en") or ""), str(draft.get("reply_hi") or "")
    same = en == hi
    draft["reply_hi"] = f"{hi} {tip.hi}".strip() if hi else ""
    draft["reply_en"] = f"{en} {tip.hi if same else tip.en}".strip()
    draft["spoken_reply"] = draft["reply_en"]
    draft["speak_text"] = draft["reply_hi"] if draft.get("speak_lang") == "hi" and draft["reply_hi"] else draft["reply_en"]


_NO_OFFER_LANES = {"clash_answer", "offer_yes", "offer_no", "undo"}
_NOT_AFTER = {"end", "confirm_pending", "cancel_pending", "snooze", "read_some", "undo"}  # the end, or an answer to the phone's own question


def after(user, draft: dict, include_private: bool, since) -> dict:
    """The end of an answer (assistant.build_draft): the brain said the offer it was handed with a day -> kept as the
    open question; a change was made (a meeting set, work given, a reminder saved) -> today's offer added. Never after
    an answer that asks something, a question opened this turn, small talk, or an answer to an offer."""
    try:
        return _after(user, draft, include_private, since)
    except Exception:  # noqa: BLE001 — the answer stands without the offer
        log.exception("the offer after an answer failed")
        return draft


def _after(user, draft: dict, include_private: bool, since) -> dict:
    if not enabled() or not isinstance(draft, dict) or draft.get("silent") or draft.get("duplicate") or silenced(user):
        return draft
    line = " ".join(str(draft.get("speak_text") or "").split())
    if not line:
        return draft
    opened = PendingAsk.objects.filter(user=user, created_at__gte=since).exists()
    if opened:
        return draft  # this turn asked something already (a clash, a which-one, an offer of its own)
    if draft.get("engine") == "act":
        for tip in HANDED.get() or []:
            if _said(tip, line):
                keep_offer(user, tip.offer, line)
                remember(user, tip)
                return draft
    changed = bool(draft.get("booked") or draft.get("saved_now") or draft.get("reminder_saved"))
    if (not changed or draft.get("engine") == "quick" or draft.get("lane") in _NO_OFFER_LANES or draft.get("needs_clarification")
            or line.endswith(("?", "？")) or draft.get("action") in _NOT_AFTER):
        return draft
    if quiet(user):
        return draft
    from . import ask  # noqa: PLC0415 — ask reads through this module's neighbours
    f = ask._Facts(user, include_private)  # noqa: SLF001
    facts = ask._diary(f, {"day": f.today.isoformat()})["days"][0]  # noqa: SLF001
    tip = offer_tip(f, f.today, facts)
    if tip is None:
        return draft
    _append(draft, tip)
    keep_offer(user, tip.offer, draft["speak_text"])
    remember(user, tip)
    log.info("offer after a change: %r", tip.hi[:120])
    return draft
