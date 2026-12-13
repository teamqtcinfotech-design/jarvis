"""The reader: understanding first (11 Dec 2026, his rule after "staff ke kitne kaam pending hain" was answered with HIS
own pending list: "why is this hard coded in the first place… you have to understand the intent").

Every sentence is read here first — by the model, not by patterns — except the few words that cannot mean two things
(core/lanes.control: the clock, "undo", "bas", "haan / nahi" to an open clash). The model gets the sentence and the
last few lines of the conversation, and writes back only what is wanted, WHOSE it is (the speaker's own diary, one
person, the whole staff, a department) and the words that matter, as a small JSON:

    "staff ke kitne kaam pending hain mujhe batao"   -> {"intent": "staff_work", "group": ""}
    "mere kitne kaam pending hain"                    -> {"intent": "my_pending"}
    "Okay kl subah 10 bje ki mansi k saath meeting schedule kro"
                                                      -> {"intent": "meeting", "who": "mansi", "when": "kal subah 10 baje"}

Code then answers exactly that reading, straight from the facts (the same lookups the full brain uses), or does the
change through the brain's own forms with their own checks. Nothing is turned back into a made-up sentence for the
patterns. A reading that does not fit one of those answers EXACTLY — progress, comparisons, what someone did, anything
needing judgment, anything a check refuses — goes to the full brain with the whole day in front of it. Never the
"closest" canned answer.

The model never decides a fact: a person must be one the sentence (or the lines just before it) names, a time must be
one the sentence says, a change needs its verb and never a "mat" / "nahi". On with the local model and with Claude."""
import json
import logging
import re
import threading
from time import monotonic

import anthropic
from django.conf import settings

from . import evidence, hinglish, ollama

log = logging.getLogger("jarvis.reader")

TIMEOUT_SECONDS = 15  # the Mac answers in 1-3 s; a longer wait is a model out of reach
# Claude (13 Dec 2026, live: the first sentences after a deploy took 12-26 s, then 1.3-2 s). A new reading form is
# prepared by Claude on its first use, and the hour's prompt is written cold; a slow reading is NOT a model out of reach.
# A sentence waits at most this long, once, and then the full brain reads it; the slow first reading is finished in the
# background (warm()) so the next sentence is quick. deploy.sh warms it right after every deploy (manage.py warm_reader).
CLAUDE_TIMEOUT_SECONDS = 8
WARM_TIMEOUT_SECONDS = 90
_WARM_EVERY_SECONDS = 600
_WARM: dict = {"lock": threading.Lock(), "at": None}
_UNREACHABLE = "unreachable"
MAX_TOKENS = 160

_WRITES = ("meeting", "work", "remind", "whatsapp", "done", "cancel", "move")
# The questions code answers from the facts: the speaker's own diary (my_*), and the people.
_READS = ("my_day", "my_count", "my_next", "my_free", "my_pending", "number", "person_work", "staff_work", "staff_count", "item_question")
INTENTS = _WRITES + _READS + ("my_plan", "staff_list", "chat", "other")
SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "who": {"type": "string"}, "what": {"type": "string"}, "when": {"type": "string"}, "target": {"type": "string"},
        "day": {"type": "string"}, "group": {"type": "string"}, "kind": {"type": "string", "enum": ["meeting", "call", ""]},
        "ask": {"type": "string", "enum": ["when", "with", "about", ""]}, "say": {"type": "string"},
        # Up to two more questions in the same sentence (10 Dec 2026, his "getting things at once"): read together, each
        # answered by code, one reply. Questions only; a change is always one to a sentence.
        "also": {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": {
            "intent": {"type": "string", "enum": list(_READS)},
            "who": {"type": "string"}, "what": {"type": "string"}, "target": {"type": "string"}, "day": {"type": "string"},
            "group": {"type": "string"}, "ask": {"type": "string", "enum": ["when", "with", "about", ""]}}, "required": ["intent"]}},
    },
    # "say" is required (10 Dec 2026: "Hi" came back as {"intent": "chat"} with no reply and went to the full brain for
    # 8.7 s): an empty string for every other intent costs three tokens.
    "required": ["intent", "say"],
}

PROMPT = """You read ONE sentence said to JARVIS, an office assistant, and return only a JSON object: what the speaker wants, whose it is about, and the words that matter. The sentence may be Hindi, English or Hinglish, with phone spellings (kl = kal, bje = baje, kro = karo, h = hai, k = ke).
"Before" (when given) is the conversation just before the sentence. Use it ONLY to understand a follow-up ("aur Mansi ke?" right after a question about Aakash's pending work is the same question about Mansi). Read the sentence itself as what is wanted now.
Copy names, time words and item words as said, in Latin letters. Never invent a name, a time, an item or a number. When unsure, intent "other".

First decide WHOSE it is about: the speaker's own diary and work (mera, meri, mere, no one else named), one named person, the whole staff or team (staff, team, sab log, sabka, sab ke), or one department (accounts wale, sales team). "Mujhe batao" only means "tell me": it does not make a question about the speaker.

intent:
Changes (only when a verb asks for one):
- meeting: fix a meeting or a call with someone. who, when, kind (meeting or call)
- work: give a task to someone. who, what (the work), when (if said)
- remind: remind the speaker himself. what, when
- whatsapp: send a WhatsApp or message. who (a name or the number as said), what (the exact words to send), when (if said)
- done: an existing item is finished. target
- cancel: cancel or delete an existing item. target
- move: change the time or day of an existing item. target, when
Questions about the SPEAKER'S OWN diary (never about anyone else's):
- my_day: what is on his day. day, what (meetings, tasks, calls or all)
- my_count: how many on his day. day, what (meetings, tasks, calls or all)
- my_next: his next meeting or item. what (meetings, or "" for anything)
- my_free: his free time. day ("abhi" for right now)
- my_pending: HIS OWN items still pending or late from before
- my_plan: show his plan for today
Questions about OTHERS:
- person_work: ONE named person's pending or open work. who
- staff_work: how much work is pending or late with the whole staff or team, or with one department. group = the department as said, "" for everyone
- staff_count: how many people are on the staff, or in one department. group
- staff_list: show who is on the staff or team. group
- number: someone's phone number. who
- item_question: when / with whom / about what an existing item is. target, ask (when, with or about)
Neither:
- chat: a greeting, small talk, thanks. say = JARVIS's own short warm reply in the speaker's language (Devanagari for Hindi or Hinglish) — an answer, never the speaker's words repeated
- other: everything else — how the team or someone is doing, progress, performance, who is behind, comparisons, what someone finished or did, someone else's day or meetings, the past, opinions, advice, analysis, why, two changes at once, a change together with a question, unclear words.
Small talk before a request ("main bhi theek hun, ...") is not the request: read the request. "How many and at what time" about one day is one my_day.
Two or three QUESTIONS in one sentence: the first in the main fields, the others in "also" (my_day, my_count, my_next, my_free, my_pending, number, person_work, staff_work, staff_count, item_question only).

who = the person's name only, nothing after it ("aakash k satg meeting" -> who "aakash"; "Sharma ji ke saath" -> who "Sharma ji").
say = "" for every intent except chat.
target = the words that name the item ("Demat", "Sharma ji wali meeting"), or "isko" when the sentence points at the item just discussed (isko, ye, wo meeting, jo abhi rakhi).
day = aaj, kal, parso, a weekday, "is hafte", "agle hafte" or a month name; "" for today.

Examples:
"staff ke kitne kaam pending hain mujhe batao" -> {"intent":"staff_work","group":""}
"स्टाफ के कितने काम pending है मुझे बताओ" -> {"intent":"staff_work","group":""}
"team ke late kaam kitne hain" -> {"intent":"staff_work","group":""}
"accounts walon ka kitna kaam baaki hai" -> {"intent":"staff_work","group":"accounts"}
"mere kitne kaam pending hain" -> {"intent":"my_pending"}
"purane kaam kya kya reh gaye" -> {"intent":"my_pending"}
"Mansi ke kitne kaam baaki hain" -> {"intent":"person_work","who":"Mansi"}
Before: "Speaker: Aakash ke kitne kaam pending hain / JARVIS: Aakash ke 4 kaam pending hain." Said: "aur Mansi ke?" -> {"intent":"person_work","who":"Mansi"}
"team ki progress kaisi hai" -> {"intent":"other"}
"kaun sabse peeche chal raha hai" -> {"intent":"other"}
"Aakash ne aaj kya kya kiya" -> {"intent":"other"}
"staff mein kitne log hain" -> {"intent":"staff_count","group":""}
"meri team dikhao" -> {"intent":"staff_list","group":""}
"kl 4 bje sharma ji k saath call rkh do" -> {"intent":"meeting","who":"sharma ji","when":"kal 4 baje","kind":"call"}
"Nikki ko kal tak GST file karne ka bolo" -> {"intent":"work","who":"Nikki","what":"GST file karna","when":"kal tak"}
"usko parso 11 baje kar do" -> {"intent":"move","target":"isko","when":"parso 11 baje"}
"Mehta ji ko whatsapp pe bol do ki file aa gayi" -> {"intent":"whatsapp","who":"Mehta ji","what":"file aa gayi"}
"kaise ho tum" -> {"intent":"chat","say":"मैं ठीक हूँ सर, आप कैसे हैं?"}
"main bhi theek hun, meri kal kitni meeting hai aur kis time, detail mein batao" -> {"intent":"my_day","day":"kal","what":"meetings"}
"Mansi ka kaam dekh ke batao sabse zaroori kya hai aur kyun" -> {"intent":"other"}
"Aakash ka number batao aur Nikki ke pending kaam bhi" -> {"intent":"number","who":"Aakash","also":[{"intent":"person_work","who":"Nikki"}]}
"aaj kya kya hai aur kal kitni meetings hain" -> {"intent":"my_day","day":"aaj","what":"all","also":[{"intent":"my_count","day":"kal","what":"meetings"}]}
"Sharma ji wali meeting kab hai aur kiske saath hai Verma ji wali" -> {"intent":"item_question","target":"Sharma ji","ask":"when","also":[{"intent":"item_question","target":"Verma ji","ask":"with"}]}
"Okay kl subah 10 bje ki mansi k saath meeting schedule kro" -> {"intent":"meeting","who":"mansi","when":"kal subah 10 baje","kind":"meeting"}
"7404119892 is number pr watsapp kro hi" -> {"intent":"whatsapp","who":"7404119892","what":"hi"}
"Ok mansi ko kl subah 12:30 bje aane ka task behjo" -> {"intent":"work","who":"mansi","what":"aane","when":"kal subah 12:30 baje"}
"Ankur sir ka number btao" -> {"intent":"number","who":"Ankur"}
"To kal 10 bje kiske saath meeting h" -> {"intent":"my_day","day":"kal","what":"meetings"}
"Mansi ki kal kitni meetings hain" -> {"intent":"other"}
"Tumhara naam kya h" -> {"intent":"chat","say":"मेरा नाम JARVIS है सर।"}
"Tumne kaha watsapp bhej diya lekin vah gaya nhi check kro kyu" -> {"intent":"other"}
"To mansi aur akash k sath ek sath meeting kaise ho skti h" -> {"intent":"other"}"""

# A change must say so, and must not say "don't".
_ACTION = re.compile(r"\b(?:rakh|rakho|rakhna|rakhdo|laga|lagao|lagana|fix|set|schedule|book|kar|karo|karna|karne|kardo|krdo|kro|kr|de|do|dena|dedo|"
                     r"bhej|bhejo|bhejna|bulao|bula|bolo|bol|kaho|keh|assign|remind|yaad|cancel|hata|hatao|delete|remove|shift|move|badal|"
                     r"whatsapp|message|msg|ho gaya|ho gya|done|complete|khatam)\b"
                     r"|रख|लगा|कर|भेज|बुला|बोल|कह|याद|हटा|बदल|हो गया|दो|दे", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:mat|mt|nahi|nahin|nhi|nai|don'?t|do not|never|na karo|na kare)\b|मत|नहीं|ना करो", re.IGNORECASE)
_DONE_WORDS = re.compile(r"\b(?:ho ?gay[aie]|ho ?gy[aie]|kar diy[aie]|kar di|kar liy[aie]|done|complete|completed|khatam|khatm|nipat|finish|finished)\b"
                         r"|हो गय|कर दिय|कर दी|कर लिय|खत्म|पूरा", re.IGNORECASE)
_DAY = re.compile(r"^(?:aaj|kal|parso|parson|today|tomorrow|abhi|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                  r"(?:is|agle|agla|next|this)\s+(?:hafte|week|mahine|month)|"
                  r"january|february|march|april|may|june|july|august|september|october|november|december|"
                  r"आज|कल|परसों|अभी)$", re.IGNORECASE)
_PRONOUN_TARGET = re.compile(r"^(?:isko|ise|ye|yeh|usko|use|wo|woh|this|that|it|इसको|इसे|ये|यह|उसको|उसे|वो)$", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
_DAY_WORDS = re.compile(r"\b(?:aaj|kal|parso|parson|today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|आज|कल|परसों",
                        re.IGNORECASE)


def enabled() -> bool:
    """On with the local model and with Claude (10 Dec 2026: one short call in place of the full brain is the thrift
    on a paid model as much as the speed on a slow one); not on GPT, whose brain path is its own."""
    from . import brains  # noqa: PLC0415 — brains reads the settings this module is read with
    return bool(getattr(settings, "JARVIS_READER", True)) and (brains.local() or brains.provider() == "anthropic")


def _claude_schema(schema):
    """The schema as Claude's structured output takes it: every object closed (additionalProperties false) and no
    array-length limits (the reader keeps "also" to two itself)."""
    if isinstance(schema, dict):
        out = {k: _claude_schema(v) for k, v in schema.items() if k not in ("maxItems", "minItems")}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_claude_schema(v) for v in schema]
    return schema


def read(user, said: str, include_private: bool = True) -> dict | None:
    """The draft for a sentence the reader understood and code answered (or did) exactly; None for the full brain."""
    if not enabled() or not (said or "").strip():
        return None
    from . import act, lanes  # noqa: PLC0415 — both build on this module's neighbours
    asked = lanes.open_ask(user)
    if asked is not None and asked.kind != "clash":
        return None  # a which-one or a yes JARVIS waits on: the full brain reads the answer with the question in front of it
    started = monotonic()
    try:
        before = act.recent_lines(user)
    except Exception:  # noqa: BLE001 — the sentence is read without them
        log.exception("reader: the lines before could not be read")
        before = ""
    reading = _ask(said, user, before)
    secs = monotonic() - started
    if reading == _UNREACHABLE:
        # The model is out of reach: the full brain would wait on it too. What code can do without it (the old shapes)
        # is better than nothing; otherwise the honest line now.
        try:
            fast = lanes.try_lanes(user, said, include_private)
        except Exception:  # noqa: BLE001
            log.exception("reader: the shapes failed while the model was out of reach")
            fast = None
        if fast is not None:
            return fast
        return _line(user, said, include_private, "Sir, I can't reach the model right now. Please say it again in a moment.",
                     "अभी मॉडल से जुड़ नहीं पा रहा। थोड़ी देर में फिर बोलिए।", "unreachable")
    if reading is None:
        return None
    intent = reading.get("intent")
    slots = _slots(reading)
    stats = dict(LAST)
    log.info("reader: %r -> %s %s in %.1f s (prompt %s, cached %s, out %s)", " ".join(said.split())[:100], intent,
             {k: v for k, v in slots.items() if v and k != "say"}, secs, stats.get("prompt_tokens"), stats.get("cached_tokens"), stats.get("output_tokens"))
    if intent == "chat":
        if asked is not None:
            return None  # a clash question is open: an answer that is not "haan" / "nahi" is the full brain's to read
        return _chat(user, said, slots["say"], include_private)
    why = _doubt(intent, slots, said, before)
    if why:
        log.info("reader: %s for %r — the full brain reads it", why, " ".join(said.split())[:80])
        return None
    also = [a for a in (reading.get("also") or []) if isinstance(a, dict)][:2]
    if also:
        return _several(user, said, include_private, intent, slots, also, started, before)
    token = act.HEARD.set(" ".join(said.split()))  # the thread keeps his words
    try:
        draft = answer(user, said, include_private, intent, slots)
    except Exception:  # noqa: BLE001 — code that breaks steps aside; the full brain reads the sentence
        log.exception("reader: the answer for %s failed", intent)
        draft = None
    finally:
        act.HEARD.reset(token)
    if draft is None:
        log.info("reader: no exact answer for %r (read as %s) — the full brain reads it", " ".join(said.split())[:80], intent)
        return None
    draft["engine"] = "reader"
    log.info("reader: %r answered as %s in %.1f s", " ".join(said.split())[:80], intent, monotonic() - started)
    return draft


def _slots(reading: dict) -> dict:
    slots = {k: _clean(reading.get(k)) for k in ("who", "what", "when", "target", "day", "group", "kind", "ask")}
    slots["who"] = _bare_name(slots["who"])
    slots["say"] = " ".join(str(reading.get("say") or "").split())[:300]  # a reply keeps its question mark
    return slots


# ------------------------------------------------------------------------------------------------- the answers
_SPAN_DAY = re.compile(r"hafte|week|mahine|month|january|february|march|april|may|june|july|august|september|october|november|december",
                       re.IGNORECASE)
_KIND_OF = {"meetings": "meetings", "meeting": "meetings", "tasks": "tasks", "task": "tasks", "kaam": "tasks", "calls": "calls", "call": "calls"}


def _what(s: dict) -> str:
    return _KIND_OF.get((s.get("what") or "").lower(), "")


def answer(user, said: str, include_private: bool, intent: str, s: dict) -> dict | None:
    """The reading answered exactly, or done through the brain's own forms; None when it is not one of those (the full
    brain reads the sentence then, nothing written)."""
    from . import lanes, orders, quick  # noqa: PLC0415 — all build on this module's neighbours

    day, what = (s.get("day") or "aaj"), _what(s)
    if intent in ("meeting", "work", "remind", "whatsapp"):
        form = orders.form_from_reading(intent, s)
        return orders.run_form(user, said, form[0], form[1], include_private) if form else None
    if intent == "done":
        return lanes._done(user, said, include_private, s["target"])  # noqa: SLF001
    if intent == "cancel":
        return lanes._cancel(user, said, include_private, s["target"])  # noqa: SLF001
    if intent == "move":
        return lanes.move_to(user, said, include_private, s["target"], s["when"])
    if intent == "item_question":
        pointed = bool(_PRONOUN_TARGET.match(s["target"] or ""))
        return lanes.about_item(user, said, include_private, "" if pointed else s["target"], s["ask"], pointed=pointed)
    if intent == "my_pending":
        return lanes._pending(user, said, include_private)  # noqa: SLF001
    if intent == "my_plan":
        return lanes._show(user, said, include_private, "today")  # noqa: SLF001
    if intent == "staff_list":
        return None if s.get("group") else lanes._show(user, said, include_private, "people")  # noqa: SLF001 — a department's card: the brain's
    if intent in ("my_day", "my_count") and _SPAN_DAY.search(day):
        return lanes._span(user, said, include_private, day, what, count_only=(intent == "my_count"))  # noqa: SLF001
    lines = _lines(user, include_private, intent, s, said=said)
    if lines is None:
        return None
    en, hi, focus, tip, offer = lines
    return quick.say(user, said, en, hi, focus=focus, tip=tip, offer=offer, shape=intent)


def _lines(user, include_private: bool, intent: str, s: dict, said: str = "", offers: bool = True) -> tuple | None:
    """(English, Hindi, focus, tip, clash offer) for a question code answers from the facts; None when it cannot say it
    exactly (a person who is not exactly one, a department not known, free time outside office hours)."""
    from . import ask, quick  # noqa: PLC0415

    f = ask._Facts(user, include_private)  # noqa: SLF001
    day, what = (s.get("day") or "aaj"), _what(s)
    if intent == "my_day":
        en, hi = quick._day_list(f, day, what)  # noqa: SLF001
        offer = quick.clash_offer_on(user, said, include_private, day, what) if offers else None
        tip = None if (offer or not offers) else quick._day_tip(f, day)  # noqa: SLF001
        return en, hi, None, tip, offer
    # After a work answer, one offer a yes carries out (core/suggest.py, 12 Dec 2026, his ask); none for several
    # questions at once (offers=False).
    if intent == "my_count":
        if not what:
            en, hi = quick._day_list(f, day, "")  # noqa: SLF001 — "kal kitna kuch hai": the day, counted by kind
        else:
            en, hi = quick._count(f, day, what)  # noqa: SLF001
        return en, hi, None, quick.offer_tip(f, day) if offers else None, None
    if intent == "my_next":
        en, hi, focus = quick._next(f, "meeting" if what == "meetings" else "")  # noqa: SLF001
        return en, hi, focus, quick.offer_tip(f, answer=f"{en} {hi}") if offers else None, None
    if intent == "my_free":
        now = day.lower() in ("abhi", "अभी")
        got = quick._free_now(f) if now else quick._free_day(f, day)  # noqa: SLF001
        tip = quick.offer_tip(f, "" if now else day, answer=" ".join(got)) if got and offers else None
        return (*got, None, tip, None) if got else None
    if intent == "person_work":
        got = quick._person_items(f, s["who"])  # noqa: SLF001
        return (*got, None, quick.offer_tip(f, person=s["who"]) if got and offers else None, None) if got else None
    if intent == "staff_work":
        got = quick._staff_work(f, s.get("group") or "")  # noqa: SLF001
        return (*got, None, quick.offer_tip(f, staff_only=True) if got and offers else None, None) if got else None
    if intent == "staff_count":
        got = quick._staff_count(f, s.get("group") or "")  # noqa: SLF001
        return (*got, None, None, None) if got else None
    if intent == "number":
        got = quick._number(user, s["who"])  # noqa: SLF001
        return (*got, None, None, None) if got else None
    return None


def _several(user, said: str, include_private: bool, intent: str, slots: dict, also: list, started: float, before: str = "") -> dict | None:
    """Two or three questions in one sentence ("Aakash ka number batao aur Nikki ke pending kaam bhi"): each answered by
    code, one reply made of their lines, one exchange in the thread. Questions only: a reading that mixes in a change,
    or any part code cannot answer exactly, goes to the full brain whole."""
    from . import act, quick  # noqa: PLC0415

    parts = [(intent, slots)]
    for a in also:
        s = _slots(a)
        s["say"] = ""
        parts.append((str(a.get("intent") or ""), s))
    lines_en, lines_hi = [], []
    for part_intent, part in parts:
        if part_intent not in _READS:
            log.info("reader: several parts with a change among them (%s) — the full brain reads it", part_intent)
            return None
        why = _doubt(part_intent, part, said, before)
        if why:
            log.info("reader: one of several parts refused (%s: %s) — the full brain reads it", part_intent, why)
            return None
    quiet = act.NO_RECORD.set(True)  # each part answers; the thread keeps the one exchange below
    try:
        for part_intent, part in parts:
            if part_intent == "item_question" or (part_intent in ("my_day", "my_count") and _SPAN_DAY.search(part.get("day") or "")) \
                    or part_intent == "my_pending":
                draft = answer(user, said, include_private, part_intent, part)
                if draft is None:
                    log.info("reader: no exact answer for the part %s — the full brain reads it", part_intent)
                    return None
                en, hi = str(draft.get("reply_en") or ""), str(draft.get("reply_hi") or "")
            else:
                got = _lines(user, include_private, part_intent, part, said=said, offers=False)
                if got is None:
                    log.info("reader: no exact answer for the part %s — the full brain reads it", part_intent)
                    return None
                en, hi = got[0], got[1]
            if (hi or en) in lines_hi or (en or hi) in lines_en:
                continue  # 13 Dec 2026: "aaj kya kaam hai, kitni meetings hain" on a day off said "आज छुट्टी है।" twice
            lines_en.append(en or hi)
            lines_hi.append(hi or en)
    finally:
        act.NO_RECORD.reset(quiet)
    draft = quick.say(user, said, " ".join(x for x in lines_en if x), " ".join(x for x in lines_hi if x), shape="several")
    draft["engine"] = "reader"
    log.info("reader: %r answered as %s in %.1f s", " ".join(said.split())[:80], [p[0] for p in parts], monotonic() - started)
    return draft


_CLAUDE_CLIENT: dict = {}


LAST: dict = {}  # the last call's tokens, for the log: prompt (all read), cached (of those), out


def _ask_claude(text: str, user=None, timeout: float = CLAUDE_TIMEOUT_SECONDS):
    """The reader's one call on Claude: the prompt cached for an hour, the reading constrained to the schema, low
    effort, and no thinking on Sonnet 5.5 (a reading needs none; it is the time and the cost of the call). One try:
    a slow reading is handed to the full brain, never waited on twice."""
    from . import ai_usage, brains  # noqa: PLC0415
    from .models import AiUsage  # noqa: PLC0415
    model = settings.JARVIS_READER_MODEL
    client = _CLAUDE_CLIENT.get("client")
    if client is None:
        client = _CLAUDE_CLIENT["client"] = brains.client(TIMEOUT_SECONDS)
    client = client.with_options(timeout=timeout, max_retries=0)
    extra = {"thinking": {"type": "between_tools"}} if model == "claude-sonnet-5-5" else {}
    response = client.messages.create(
        model=model, max_tokens=MAX_TOKENS + 400,
        system=[{"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
        messages=[{"role": "user", "content": text}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": _claude_schema(SCHEMA)}}, **extra)
    usage = getattr(response, "usage", None)
    cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    LAST.update(prompt_tokens=int(getattr(usage, "input_tokens", 0) or 0) + cached + int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
                cached_tokens=cached, output_tokens=int(getattr(usage, "output_tokens", 0) or 0))
    try:
        ai_usage.record(user, AiUsage.Kind.COMMAND, response)
    except Exception:  # noqa: BLE001 — the count is extra; the reading is the point
        log.debug("reader usage not recorded", exc_info=True)
    return response


def warm() -> float | None:
    """One throwaway reading on Claude with a long wait, so the reading form is prepared and the hour's prompt is
    written before he speaks: after a deploy (manage.py warm_reader) and after a sentence whose reading was slow. At
    most one at a time and one in _WARM_EVERY_SECONDS. The seconds it took; None when nothing was done."""
    if not enabled() or _brain_is_local():
        return None
    if not _WARM["lock"].acquire(blocking=False):
        return None
    try:
        now = monotonic()
        if _WARM["at"] is not None and now - _WARM["at"] < _WARM_EVERY_SECONDS:
            return None
        _WARM["at"] = now
        started = monotonic()
        _ask_claude("Said: hello", None, timeout=WARM_TIMEOUT_SECONDS)
        secs = monotonic() - started
        log.info("reader: warmed on Claude in %.1f s", secs)
        return secs
    finally:
        _WARM["lock"].release()


def warm_in_background() -> None:
    def run():
        try:
            warm()
        except Exception as err:  # noqa: BLE001 — a warm-up that fails changes nothing; the next sentence tries again
            log.warning("reader: the warm-up failed (%s)", type(err).__name__)
    threading.Thread(target=run, name="reader-warm", daemon=True).start()


def _brain_is_local() -> bool:
    from . import brains  # noqa: PLC0415
    return brains.local()


# ------------------------------------------------------------------------------------------------- the model's call
def _ask(said: str, user=None, before: str = "") -> dict | None:
    """The one call: the sentence, with the few lines just before it for a follow-up (what "isko" points at is code's
    to find, from the server's own record), and his phone's spellings read as the words they are ("cal" = kal)."""
    text = f"Said: {' '.join(hinglish.normalise(said).split())[:400]}"
    if before:
        text = f"Before:\n{before[-1200:]}\n\n{text}"
    from . import brains  # noqa: PLC0415
    try:
        if brains.local():
            response = ollama.client(TIMEOUT_SECONDS).messages.create(
                model=ollama.model_name(), max_tokens=MAX_TOKENS, system=PROMPT, messages=[{"role": "user", "content": text}],
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}})
            LAST.update({k: ollama.LAST.get(k) for k in ("prompt_tokens", "cached_tokens", "output_tokens")})
        else:
            response = _ask_claude(text, user)
    except anthropic.APITimeoutError:
        if brains.local():
            log.warning("reader: the model could not be reached (APITimeoutError): the honest line, no wait on the full brain")
            return _UNREACHABLE
        # Claude answered nothing in time: slow (a cold start), not gone. The full brain reads this sentence; the
        # reading is finished in the background so the next one is quick.
        log.warning("reader: Claude took over %s s (a cold start?): the full brain reads it; warming in the background",
                    CLAUDE_TIMEOUT_SECONDS)
        warm_in_background()
        return None
    except anthropic.APIConnectionError as err:
        log.warning("reader: the model could not be reached (%s): the honest line, no wait on the full brain", type(err).__name__)
        return _UNREACHABLE
    except Exception as err:  # noqa: BLE001 — the reader is a shortcut; the full brain is the road
        log.warning("reader: the model's call failed (%s); the full brain reads it", type(err).__name__)
        return None
    if getattr(response, "stop_reason", "") == "refusal":
        return None  # the full brain reads it
    raw = "".join(getattr(b, "text", "") or "" for b in response.content if getattr(b, "type", "") == "text").strip()
    try:
        data = json.loads(raw)
    except ValueError:
        log.info("reader: not JSON (%r); the full brain reads it", raw[:120])
        return None
    if not isinstance(data, dict) or data.get("intent") not in INTENTS:
        return None
    return data


# ------------------------------------------------------------------------------------------------- checks
def _clean(value) -> str:
    text = " ".join(str(value or "").replace("\n", " ").split())
    return text.strip("\"'“”`.,;:!?।")[:160]


# A name ends where a small word of the sentence begins (10 Dec 2026: "aakash k satg" — the phone's "k saath" — came
# back as the person). Lower case only: "R K Sharma" keeps its initial.
_NAME_END = re.compile(r"\s+(?:k|ke|ki|ka|ko|se|ne|sath|saath|satg|sang|wale|wali|wala|aur|or|के|की|का|को|से|ने|साथ)(?=\s|$).*$")


def _bare_name(who: str) -> str:
    if re.fullmatch(r"\+?[\d\s-]{10,16}", who or ""):
        return who
    return _NAME_END.sub("", who or "").strip()


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-zऀ-ॿ]+", (text or "").lower()) if len(w) >= 3]


def _in_sentence(part: str, said: str) -> bool:
    """Every real word of `part` is said: by its letters or by its sound in either script (never a word the model
    brought in)."""
    words = [w for w in _words(part) if w not in ("ji", "sir", "sahab", "wali", "wala", "wale", "meeting", "call", "task", "kaam")]
    if not words:
        return True
    heard = hinglish.normalise(said).lower()
    return all(w in heard or evidence.names_match(said, w) for w in words)


def _doubt(intent: str, s: dict, said: str, before: str = "") -> str:
    """Why this reading is not to be done by code ("" when it is sound). A name may come from the lines just before
    ("unke kitne kaam pending hain" after a question about Mansi); a time, an item or the words of a message only from
    the sentence itself."""
    if intent == "other":
        return "read as other"
    if intent not in INTENTS:
        return f"an intent not known ({intent!r})"
    plain = hinglish.normalise(said)
    if intent in _WRITES:
        if _NEGATION.search(plain):
            return "a change with a no in it"
        if intent == "done" and not _DONE_WORDS.search(plain):
            return "done with no word of done"
        if intent != "done" and not _ACTION.search(plain):
            return "a change with no verb"
    needs = {"meeting": ("who", "when"), "work": ("who", "what"), "remind": ("what", "when"), "whatsapp": ("who", "what"),
             "done": ("target",), "cancel": ("target",), "move": ("target", "when"), "item_question": ("target", "ask"),
             "number": ("who",), "person_work": ("who",)}.get(intent, ())
    missing = [k for k in needs if not s.get(k)]
    if missing:
        return "missing " + ", ".join(missing)
    number = bool(re.fullmatch(r"\+?[\d\s-]{10,16}", s["who"] or ""))
    if s["who"] and not number and not _in_sentence(s["who"], said) and not (intent not in _WRITES and before and _in_sentence(s["who"], before)):
        return f"a person not in the sentence ({s['who']!r})"
    if s["who"] and number and re.sub(r"\D", "", s["who"])[-10:] not in re.sub(r"\D", "", said):
        return "a number not in the sentence"
    if s.get("group") and not _in_sentence(s["group"], said):
        return f"a department not in the sentence ({s['group']!r})"
    if s["target"] and not _PRONOUN_TARGET.match(s["target"]) and not _in_sentence(s["target"], said):
        return f"an item not in the sentence ({s['target']!r})"
    if s["when"]:
        said_digits = set(_DIGITS.findall(plain))
        said_days = {d.lower() for d in _DAY_WORDS.findall(plain)}
        if not set(_DIGITS.findall(s["when"])) <= said_digits or not {d.lower() for d in _DAY_WORDS.findall(s["when"])} <= said_days:
            return f"a time not in the sentence ({s['when']!r})"
    if s["day"] and not _DAY.match(s["day"]):
        return f"a day word not understood ({s['day']!r})"
    if s["day"] and s["day"].lower() not in ("aaj", "today", "आज") and not _in_sentence(s["day"], said)             and not ({d.lower() for d in _DAY_WORDS.findall(s["day"])} and {d.lower() for d in _DAY_WORDS.findall(s["day"])} <= {d.lower() for d in _DAY_WORDS.findall(plain)}):
        return f"a day not in the sentence ({s['day']!r})"
    if intent in ("work", "remind") and not _in_sentence(s["what"], said):
        return "work not in the sentence"
    if intent == "whatsapp" and not all(w in plain.lower() for w in _words(s["what"])[:6]):
        return "message words not in the sentence"
    return ""


# ------------------------------------------------------------------------------------------------- small talk
def _echo(say: str, said: str) -> bool:
    """The reply is his own words back (10 Dec 2026: "kaise ho tum" answered "कैसे हो तुम"): the same words, in either script."""
    a = [evidence.sounds(w) for w in re.findall(r"[A-Za-zऀ-ॿ]+", say or "")]
    b = [evidence.sounds(w) for w in re.findall(r"[A-Za-zऀ-ॿ]+", said or "")]
    return len(a) >= 2 and (a == b or (len(a) <= len(b) + 1 and set(a) <= set(b)))  # "Hi" for "Hi" is a fine reply


def _chat(user, said: str, say: str, include_private: bool) -> dict | None:
    if not say:
        return None
    if _echo(say, said):
        log.info("reader: the reply was his own words back (%r); the full brain answers", say[:60])
        return None
    from . import ai_brain  # noqa: PLC0415
    hindi = bool(ai_brain._DEVANAGARI.search(say))  # noqa: SLF001
    return _line(user, said, include_private, "" if hindi else say, say if hindi else "", "chat")


def _line(user, said: str, include_private: bool, en: str, hi: str, name: str) -> dict:
    """A line said for the sentence, with the lanes' own bookkeeping (the thread knows it)."""
    from . import lanes, services  # noqa: PLC0415
    act, t = lanes._turn(user, said, include_private)  # noqa: SLF001
    if name == "unreachable":
        en = en.replace("Sir", services.address_of(user), 1)
        hi = f"{services.address_hi_of(user)}, {hi}"
    draft = lanes._finish(act, t, user, said, en, hi, name)  # noqa: SLF001
    draft["engine"] = "reader"
    return draft

