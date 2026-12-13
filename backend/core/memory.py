"""What JARVIS knows for good, and how it learns (26 Nov 2026; after each conversation since 11 Dec 2026).

Four things live here:

- The memory block: every lasting fact about this person (what they said to remember, and what JARVIS learned), in
  front of the brain on every turn (core/act.py, core/ask.py), grouped as people, preferences, habits, corrections.
- The diary (11 Dec 2026, his "as an MD I start chatting... you must know everything about that person, what he asked,
  what topics he discussed"): one note per conversation, what was talked about, decided and left open. The last
  week's notes ride with the memory block (<recent_talks>); older ones are found with the past_talks lookup.
- The reading: about ten minutes after a conversation goes quiet, its part of the day's thread (BrainThread, from
  where the last reading stopped) is read by the strong model in ONE call for the diary note and the facts worth
  keeping: who people are to the speaker, how they like things done, regular patterns, and every correction they
  made. The model gets the facts already known and answers with a diff (add / update / remove), applied only to
  what JARVIS learned itself: a note the speaker asked to keep is never changed here. The night only reads what a
  day left unread (the worker was down).
- Corrections, at once: "galat", "nahi, aise nahi", "mera matlab…" after a reply is read as a correction by the
  brain (the turn is marked), the rule it teaches goes into memory the same minute, and the exchange becomes a
  BankCase: `manage.py bank run` replays it against the real model later, so the mistake stays fixed.

Everything here is the owner's own: the MD's memories and diary never reach the PA, and the PA's never reach the MD.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta

import anthropic
from django.conf import settings
from django.utils import timezone

from . import ai_brain, ai_usage, brains
from . import timeutils as tu
from .models import AiUsage, BankCase, BrainThread, ConversationNote, Memory, User

log = logging.getLogger("jarvis.memory")

LEARNED_LIMIT = 150          # learned facts kept per person (the night's reading prunes what no longer holds)
NOTE_CHARS = 300
TRANSCRIPT_CHARS = 60_000    # the day's thread, in plain words, as the night's reading sees it
RESULT_CHARS = 240           # a tool result, cut, in that transcript
QUIET_MINUTES = 10           # a conversation is read once it has been quiet this long
DIARY_DAYS = 7               # the last week's notes ride with the memory block
DIARY_NOTES = 30             # at most this many of them
DIARY_CHARS = 320            # one note as the prompt carries it
TALK_CHARS = 600             # a note's text as kept
FIND_NOTES = 8               # notes a past_talks lookup returns

# The words that open a correction of the last reply or action. Short openings only: "nahi" alone in the middle of
# a long sentence is not a correction of JARVIS; "nahi, Sharma ji wali" is.
CORRECTION = re.compile(
    r"^\s*(?:"
    r"galat|ghalat|wrong|that'?s wrong|not that|no[,!.]? not|nahi[,!.]? (?:ye|yeh|wo|woh|us|is|aise|aisa|not|that)|nhi[,!.]? (?:ye|yeh|wo|woh|us|is|aise|aisa)"
    r"|aise nahi|aisa nahi|aise nhi|aisa nhi|ye nahi|yeh nahi|wo nahi|woh nahi|ye wala nahi|wo wala nahi"
    r"|mera matlab|matlab (?:ye|wo|yeh|woh)|i mean|i meant|not (?:this|that) one|no[,!.]? i (?:said|meant)"
    r"|गलत|ग़लत|ऐसे नहीं|ऐसा नहीं|ये नहीं|यह नहीं|वो नहीं|वह नहीं|मेरा मतलब|नहीं[,!.]? (?:ये|यह|वो|वह|उस|इस|ऐसे|ऐसा)"
    r")(?=[\s,.!?।]|$)",  # a whole word (Devanagari vowel signs are not "word" characters to \b)
    re.IGNORECASE,
)

_KIND_LABELS = {
    Memory.Kind.PERSON: "People",
    Memory.Kind.PREFERENCE: "How {address} likes things done",
    Memory.Kind.HABIT: "Habits and regular patterns",
    Memory.Kind.CORRECTION: "Corrections (mistakes made once; never again)",
    Memory.Kind.NOTE: "Notes {address} asked to keep",
}
_KIND_ORDER = (Memory.Kind.NOTE, Memory.Kind.PERSON, Memory.Kind.PREFERENCE, Memory.Kind.HABIT, Memory.Kind.CORRECTION)

LEARN_PROMPT = """You read one conversation between {reader} (addressed as "{address}") and JARVIS, their assistant, and do two things: write JARVIS's diary note of it, and keep JARVIS's lasting memory about this person up to date.

THE DIARY NOTE: the way an assistant remembers a talk with their boss: what was talked about and what was decided or done, in one or two short plain sentences (English or Roman Hinglish; names and titles as they are; "Asked who is behind on work: Nikki had 2 late (GST). Gave Aakash the brochure for Friday."), what was left open or promised for later ("Wants to check Nikki's GST work again tomorrow"; "" when nothing), and the people and subjects as topics. A conversation of greetings, fillers or nothing worth remembering: "note": null.

THE LASTING MEMORY. Worth keeping, as one short plain sentence each (English or Roman Hinglish, as the speaker talks; names and titles as they are):
- person: who someone is to the speaker ("Mehta ji is the Pune distributor", "Nikki handles GST and bank work").
- preference: how the speaker likes things done, said or shown ("Meetings are 30 minutes unless said", "Say the time, never the date, for today's items").
- habit: a regular pattern seen more than once or stated as a rule ("Mehta ji's meeting is every Friday 4 PM", "Calls the bank on Monday mornings").
- correction: a mistake JARVIS made and what was wanted instead, as a rule for next time ("'Sharma ji wali' means the GST meeting with Sharma ji, not the Sharma Traders call").

Not worth keeping: one-off items of the day (a single meeting, a task given once), numbers, dates and times that belong to one item, anything already in the facts below (unless the day changed it), guesses, phone numbers, bank details, passwords, health or family matters the speaker did not ask JARVIS to remember.

The facts JARVIS already holds are listed with a handle in [brackets]. Facts the speaker asked JARVIS to keep (marked said) are read-only: never update or remove them. For the learned ones: update a fact when the day refined it, remove one the day proved wrong, add what is new. Keep each fact under 200 characters. Add nothing when the day taught nothing: an empty diff is a fine answer.

<earlier> (when present) is what came before this conversation the same day, for context only: write nothing about it.

Reply with ONLY a JSON object, no other text:
{{"note": {{"text": "...", "open": "...", "topics": ["..."]}} or null, "add": [{{"kind": "person|preference|habit|correction", "text": "..."}}], "update": [{{"handle": "...", "text": "..."}}], "remove": ["handle", ...]}}"""


def enabled() -> bool:
    return bool(ai_brain.ai_key() and settings.JARVIS_AI_ENABLED)


# ------------------------------------------------------------------------------------------------- the block
def items(user: User) -> list[Memory]:
    """Everything JARVIS knows about this person, oldest first within a kind (the newest learned facts come last)."""
    return sorted(Memory.objects.filter(owner=user), key=lambda m: (_KIND_ORDER.index(m.kind) if m.kind in _KIND_ORDER else 9, m.created_at))


def block(user: User, address: str = "Sir") -> str:
    """The <memory> text for the brain's prompts: grouped by kind; "" when JARVIS knows nothing yet."""
    rows = items(user)
    if not rows:
        return ""
    groups: dict[str, list[str]] = {}
    for m in rows:
        label = _KIND_LABELS.get(m.kind, _KIND_LABELS[Memory.Kind.NOTE]).format(address=address)
        groups.setdefault(label, []).append("- " + " ".join(m.text.split())[:NOTE_CHARS])
    body = "\n".join(f"{label}:\n" + "\n".join(lines) for label, lines in groups.items())
    return f"<memory>\n{body}\n</memory>"


def context(user: User, address: str = "Sir", today: date | None = None) -> str:
    """What rides in front of the brain for good: the memory block and the last week's diary (one cached block: it
    changes a few times a day, when a conversation is read)."""
    return "\n\n".join(part for part in (block(user, address), diary_block(user, today)) if part)


# ------------------------------------------------------------------------------------------------- the diary
def _when(n: ConversationNote) -> str:
    start = tu.to_local(n.started_at)
    return f"{start:%a %d %b}, {tu.fmt_time(start)}"


def _note_line(n: ConversationNote, chars: int = DIARY_CHARS) -> str:
    text = " ".join(n.text.split())
    if n.open_text.strip():
        text += " Open: " + " ".join(n.open_text.split())
    return f"- {_when(n)}: {text[:chars]}"


def diary_block(user: User, today: date | None = None) -> str:
    """<recent_talks>: the last week's conversations, oldest first; "" when there were none."""
    today = today or tu.today_local()
    notes = list(ConversationNote.objects.filter(owner=user, day__gte=today - timedelta(days=DIARY_DAYS))
                 .order_by("-ended_at")[:DIARY_NOTES])
    if not notes:
        return ""
    lines = "\n".join(_note_line(n) for n in reversed(notes))
    return f"<recent_talks>\n{lines}\n</recent_talks>"


def left_open(user: User, today: date | None = None) -> ConversationNote | None:
    """Where the last conversation of an earlier day left off, when it left something open (for the day's first turn:
    "kal X ki baat adhuri thi"); only the very last one, and only from the last three days, so a thing is raised once
    and never after a later talk moved on."""
    today = today or tu.today_local()
    last = (ConversationNote.objects.filter(owner=user, day__lt=today, day__gte=today - timedelta(days=3))
            .order_by("-ended_at").first())
    return last if last is not None and last.open_text.strip() else None


def find_talks(user: User, words: str = "", day_from: date | None = None, day_to: date | None = None) -> list[dict]:
    """Past conversations by words (a person, a subject) and/or days, newest first (encrypted: matched here, not in
    the database)."""
    qs = ConversationNote.objects.filter(owner=user)
    if day_from:
        qs = qs.filter(day__gte=day_from)
    if day_to:
        qs = qs.filter(day__lte=day_to)
    wanted = [w for w in re.findall(r"\w+", (words or "").lower()) if len(w) > 1 and w not in _FIND_SKIP]
    out = []
    for n in qs.order_by("-ended_at")[:400]:
        hay = f"{n.text} {n.open_text} {n.topics}".lower()
        if wanted and not all(w in hay for w in wanted):
            continue
        out.append({"when": _when(n), "day": n.day.isoformat(), "talked": n.text, "open": n.open_text, "topics": n.topics})
        if len(out) >= FIND_NOTES:
            break
    return out


_FIND_SKIP = {"ki", "ka", "ke", "ko", "se", "baat", "baare", "mein", "me", "about", "the", "and", "aur", "hui", "thi", "tha",
              "what", "kya", "did", "we", "humne", "maine", "talk", "talked", "discuss", "discussed"}


def forget(user: User, words: str) -> dict:
    """"Ye bhool jao" / "Mehta ji wali baat bhool jao": the facts and diary notes these words name are deleted (a fact
    when every word is in it, or it is word for word the same). More than three facts named = nothing deleted, the
    candidates come back so the one meant is asked."""
    wanted = [w for w in re.findall(r"\w+", (words or "").lower()) if len(w) > 1 and w not in _FIND_SKIP]
    if not wanted:
        return {"error": "say what to forget"}
    exact = " ".join((words or "").lower().split())
    facts = [m for m in Memory.objects.filter(owner=user)
             if " ".join(m.text.lower().split()) == exact or all(w in m.text.lower() for w in wanted)]
    notes = [n for n in ConversationNote.objects.filter(owner=user)
             if all(w in f"{n.text} {n.open_text} {n.topics}".lower() for w in wanted)]
    if len(facts) > 3:
        return {"forgotten": 0, "which": [m.text for m in facts[:6]], "note": "several facts match: ask which one"}
    for m in facts:
        m.delete()
    for n in notes[:10]:
        n.delete()
    return {"done": True, "forgotten": len(facts) + min(len(notes), 10), "facts": [m.text for m in facts],
            "conversations": min(len(notes), 10)}


def note(user: User, text: str, kind: str = Memory.Kind.PREFERENCE, source: str = Memory.Source.LEARNED) -> Memory | None:
    """One learned fact, kept unless the same words are already there (or the learned shelf is full)."""
    text = " ".join((text or "").split())[:NOTE_CHARS]
    if not text:
        return None
    if kind not in Memory.Kind.values:
        kind = Memory.Kind.PREFERENCE
    low = text.lower()
    for m in Memory.objects.filter(owner=user):
        if " ".join(m.text.split()).lower() == low:
            return m
    if source == Memory.Source.LEARNED and Memory.objects.filter(owner=user, source=Memory.Source.LEARNED).count() >= LEARNED_LIMIT:
        # Full: the oldest learned fact of the least lasting kind makes room (corrections and people stay longest).
        victims = Memory.objects.filter(owner=user, source=Memory.Source.LEARNED).order_by("created_at")
        for shelf in (Memory.Kind.PREFERENCE, Memory.Kind.HABIT, Memory.Kind.PERSON, Memory.Kind.CORRECTION):
            old = victims.filter(kind=shelf).first()
            if old is not None:
                old.delete()
                break
    return Memory.objects.create(owner=user, text=text, kind=kind, source=source)


# ------------------------------------------------------------------------------------------------- corrections
def is_correction(text: str) -> bool:
    return bool(CORRECTION.search(text or ""))


def split_turns(messages: list) -> list[list]:
    """The thread's messages grouped by turn: each turn starts with the user message that carries <turn now=…>."""
    turns: list[list] = []
    for m in messages:
        content = m.get("content")
        starts = (m.get("role") == "user" and isinstance(content, list) and content
                  and content[0].get("type") == "text" and str(content[0].get("text") or "").lstrip().startswith("<turn "))
        if starts or not turns:
            turns.append([m])
        else:
            turns[-1].append(m)
    return turns


def expected_of(turn_messages: list) -> dict:
    """What a turn did, as the bank checks it: its tool calls (name and input) and the reply it ended with."""
    tools, say_en = [], ""
    for m in turn_messages:
        if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
            continue
        for b in m["content"]:
            if b.get("type") == "tool_use":
                tools.append({"name": b.get("name"), "input": b.get("input") or {}})
            elif b.get("type") == "text":
                try:
                    data = json.loads(str(b.get("text") or ""))
                except ValueError:
                    data = None
                if isinstance(data, dict) and data.get("say_en"):
                    say_en = str(data["say_en"])
    return {"tools": tools, "say_en": say_en}


def record_correction(user: User, day: date, said: str, before: list, turn: list, learned: str = "") -> BankCase | None:
    """The corrected turn and the correction turn, kept as one bank case (nothing when the corrected turn is missing)."""
    if not before or not turn:
        return None
    first = turn[0]
    return BankCase.objects.create(
        user=user, day=day, said=" ".join(said.split())[:1500],
        before_json=json.dumps(before, ensure_ascii=False, default=str),
        turn_json=json.dumps(first, ensure_ascii=False, default=str),
        expected_json=json.dumps(expected_of(turn), ensure_ascii=False, default=str),
        learned=" ".join((learned or "").split())[:NOTE_CHARS],
    )


# ------------------------------------------------------------------------------------------------- the night
def transcript(messages: list) -> str:
    """The day's thread in plain words: what was said, what JARVIS looked up and did, and what it answered."""
    lines: list[str] = []
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        if m.get("role") == "user":
            for b in content:
                if b.get("type") == "text":
                    text = str(b.get("text") or "")
                    said = re.search(r"<said>(.*?)</said>", text, re.DOTALL)
                    if said:
                        flag = " (correcting JARVIS)" if "<correction>" in text else ""
                        lines.append(f"Speaker{flag}: " + " ".join(said.group(1).split())[:600])
                elif b.get("type") == "tool_result":
                    lines.append("  -> " + " ".join(str(b.get("content") or "").split())[:RESULT_CHARS])
        else:
            for b in content:
                if b.get("type") == "tool_use":
                    args = json.dumps(b.get("input") or {}, ensure_ascii=False)
                    lines.append(f"  JARVIS {b.get('name')}: {args[:300]}")
                elif b.get("type") == "text":
                    try:
                        data = json.loads(str(b.get("text") or ""))
                    except ValueError:
                        data = None
                    if isinstance(data, dict) and data.get("say_en"):
                        lines.append("JARVIS: " + " ".join(str(data["say_en"]).split())[:600])
    text = "\n".join(lines)
    return text[-TRANSCRIPT_CHARS:] if len(text) > TRANSCRIPT_CHARS else text


def _client():
    # The local model, GPT or Claude: the same calls, the same answer shape (core/brains.py).
    return brains.client(settings.JARVIS_AI_ANSWER_TIMEOUT_SECONDS)


def _ask_model(user: User, prompt: str, body: str) -> dict | None:
    """The night's reading, from the strong model: the diff as a dict, or None when it could not be reached."""
    try:
        response = _client().messages.create(
            model=settings.JARVIS_AI_ACT_STRONG_MODEL, max_tokens=3000,
            system=[{"type": "text", "text": prompt}],
            messages=[{"role": "user", "content": body}],
            output_config={"effort": settings.JARVIS_AI_ACT_EFFORT},
        )
    except (anthropic.APIConnectionError, anthropic.APIStatusError, anthropic.RateLimitError) as err:
        log.warning("memory: the model could not be reached for the night's reading (%s)", type(err).__name__)
        return None
    ai_usage.record(user, AiUsage.Kind.COMMAND, response)
    text = "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", "") == "text")
    found = re.search(r"\{.*\}", text, re.DOTALL)
    for candidate in (text.strip(), found.group(0) if found else ""):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    log.warning("memory: the night's reading did not come back as a diff")
    return None


_TURN_AT = re.compile(r'<turn now="[A-Za-z]+ (\d{1,2} [A-Za-z]+ \d{4}), (\d{1,2}:\d{2})')
EARLIER_CHARS = 1500  # the same day's talk before this conversation, as context for the reading


def _turn_times(messages: list) -> list[datetime]:
    """When each turn of these messages began, from the turn's own <turn now=…> (in order; unreadable ones skipped)."""
    out = []
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if m.get("role") != "user" or not isinstance(content, list) or not content:
            continue
        found = _TURN_AT.search(str(content[0].get("text") or "") if isinstance(content[0], dict) else "")
        if found:
            try:
                out.append(datetime.strptime(f"{found.group(1)} {found.group(2)}", "%d %B %Y %H:%M").replace(tzinfo=tu.IST))
            except ValueError:
                continue
    return out


def _mark(row: BrainThread, upto: int, final: bool) -> None:
    row.learned_upto, row.learned_turns = upto, row.turns
    fields = ["learned_upto", "learned_turns"]
    if final:
        row.learned = True
        fields.append("learned")
    BrainThread.objects.filter(id=row.id).update(**{f: getattr(row, f) for f in fields})  # updated_at stays: it is the thread's last word


def learn_day(row: BrainThread, address: str = "Sir", reader: str = "the speaker", final: bool = True) -> dict:
    """The part of a day's thread not read yet (one conversation, or what a day left unread) read in one call: the
    diary note of it, and the diff applied to what JARVIS learned. Marks it read (also when there was nothing in it);
    leaves it unread when the model could not be reached, to try again. `final`: the day is over (the night)."""
    try:
        messages = json.loads(row.messages_json or "[]")
    except ValueError:
        messages = []
    messages = messages if isinstance(messages, list) else []
    start = min(row.learned_upto, len(messages))
    new = messages[start:]
    text = transcript(new)
    out = {"added": 0, "updated": 0, "removed": 0, "noted": 0}
    if not text.strip():
        _mark(row, len(messages), final)
        return out
    known = items(row.user)
    handles = {f"m{i + 1}": m for i, m in enumerate(known)}
    facts = "\n".join(f"[{h}] ({m.kind}, {m.source}) {' '.join(m.text.split())}" for h, m in handles.items()) or "(nothing yet)"
    earlier = transcript(messages[:start])[-EARLIER_CHARS:] if start else ""
    times = _turn_times(new)
    body = (f"<known_facts>\n{facts}\n</known_facts>\n"
            + (f"<earlier>\n{earlier}\n</earlier>\n" if earlier.strip() else "")
            + f"<conversation date=\"{row.day.isoformat()}\""
            + (f" from=\"{times[0]:%H:%M}\" to=\"{times[-1]:%H:%M}\"" if times else "")
            + f">\n{text}\n</conversation>")
    diff = _ask_model(row.user, LEARN_PROMPT.format(reader=reader, address=address), body)
    if diff is None:
        return out
    out["noted"] = _keep_note(row, diff.get("note"), times)
    for h in diff.get("remove") or []:
        m = handles.get(str(h))
        if m is not None and m.source == Memory.Source.LEARNED:
            m.delete()
            out["removed"] += 1
    for u in diff.get("update") or []:
        if not isinstance(u, dict):
            continue
        m = handles.get(str(u.get("handle") or ""))
        new = " ".join(str(u.get("text") or "").split())[:NOTE_CHARS]
        if m is not None and m.source == Memory.Source.LEARNED and new and new != m.text:
            m.text = new
            m.save(update_fields=["text", "updated_at"])
            out["updated"] += 1
    for a in diff.get("add") or []:
        if not isinstance(a, dict):
            continue
        before = Memory.objects.filter(owner=row.user).count()
        made = note(row.user, str(a.get("text") or ""), kind=str(a.get("kind") or Memory.Kind.PREFERENCE))
        if made is not None and Memory.objects.filter(owner=row.user).count() > before:
            out["added"] += 1
    _mark(row, len(messages), final)
    log.info("memory: %s read for %s: note %d, +%d ~%d -%d", row.day, row.user.username, out["noted"], out["added"], out["updated"], out["removed"])
    return out


def _keep_note(row: BrainThread, raw, times: list[datetime]) -> int:
    """The diary note the reading wrote (none for a talk of greetings): kept with when the conversation was."""
    if not isinstance(raw, dict):
        return 0
    text = " ".join(str(raw.get("text") or "").split())[:TALK_CHARS]
    if not text:
        return 0
    topics = raw.get("topics") or []
    topics = ", ".join(" ".join(str(x).split()) for x in topics if str(x).strip()) if isinstance(topics, list) else str(topics)
    fallback = tu.to_local(row.updated_at) or tu.now_local()
    ConversationNote.objects.create(
        owner=row.user, day=row.day, started_at=times[0] if times else fallback, ended_at=times[-1] if times else fallback,
        text=text, open_text=" ".join(str(raw.get("open") or "").split())[:NOTE_CHARS], topics=topics[:NOTE_CHARS])
    return 1


def _read(rows, final_before: date) -> int:
    from . import services  # noqa: PLC0415 — services imports the models this module reads

    done = 0
    for row in rows:
        try:
            learn_day(row, address=services.address_of(row.user), reader=services.role_label(row.user), final=row.day < final_before)
            done += 1
        except Exception:  # noqa: BLE001 — one bad thread must not stop the others
            log.exception("memory: the reading failed for %s on %s", row.user.username, row.day)
    return done


def learn_recent(now=None) -> int:
    """Each conversation of today (and of yesterday, for one that ran past midnight) that has new turns and has been
    quiet for QUIET_MINUTES: read now, so JARVIS knows it within minutes instead of the next morning. Returns how many
    threads were read."""
    if not enabled():
        return 0
    moment = now or timezone.now()
    today = tu.to_local(moment).date()
    from django.db.models import F  # noqa: PLC0415

    rows = (BrainThread.objects.filter(day__gte=today - timedelta(days=1), learned=False, turns__gt=F("learned_turns"),
                                       updated_at__lte=moment - timedelta(minutes=QUIET_MINUTES))
            .select_related("user").order_by("day", "updated_at"))
    return _read(rows, today)


def learn_pending(now=None) -> int:
    """Every finished day not yet read to the end (the worker was down, or a conversation ran up to midnight): read
    now, and the day marked read. Returns how many threads were read."""
    if not enabled():
        return 0
    today = tu.to_local(now).date() if now else tu.today_local()
    rows = BrainThread.objects.filter(learned=False, day__lt=today, turns__gt=0).select_related("user").order_by("day")
    return _read(rows, today)
