"""The reader (10 Dec 2026, his go after the architecture note: "AI understands, code executes"). A sentence no lane
takes used to go to the full brain — the whole prompt, nineteen tools, the day's thread, about 8,000 tokens read for
every sentence, 7-10 s on his Mac. The reader is ONE short call instead: the local model reads a ~600-token prompt and
writes back only what is wanted and its words, as a small JSON —

    "Okay kl subah 10 bje ki mansi k saath meeting schedule kro"
        -> {"intent": "meeting", "who": "mansi", "when": "kal subah 10 baje"}

— and code does the rest: the reading becomes the sentence the lanes already know ("kal subah 10 baje mansi ke saath
meeting rakh do") and the lanes do it, with their own checks (the person is resolved by the server, the time by the
server's reading, a clash becomes the clash question). Small talk is answered in the same call. Anything that needs
judgment ("other") goes on to the full brain as before, and so does every reading that fails a check here or a check
in the lanes: nothing is written then.

The model never decides a fact: a person must be one the sentence (or what was just discussed) names, a time must be
one the sentence says, a change needs its verb and never a "mat" / "nahi". On when settings.JARVIS_READER and the brain
is the local model (core/brains.py)."""
import json
import logging
import re
from time import monotonic

import anthropic
from django.conf import settings

from . import evidence, hinglish, ollama

log = logging.getLogger("jarvis.reader")

TIMEOUT_SECONDS = 15  # the Mac answers in 1-3 s; a longer wait is a model out of reach
_UNREACHABLE = "unreachable"
MAX_TOKENS = 160

INTENTS = ("meeting", "work", "remind", "whatsapp", "done", "cancel", "move", "item_question", "number", "person_work",
           "list", "count", "next", "free", "pending", "plan", "team", "chat", "other")
SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "who": {"type": "string"}, "what": {"type": "string"}, "when": {"type": "string"}, "target": {"type": "string"},
        "day": {"type": "string"}, "kind": {"type": "string", "enum": ["meeting", "call", ""]},
        "ask": {"type": "string", "enum": ["when", "with", "about", ""]}, "say": {"type": "string"},
        # Up to two more questions in the same sentence (10 Dec 2026, his "getting things at once"): read together, each
        # answered by code, one reply. Questions only; a change is always one to a sentence.
        "also": {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": {
            "intent": {"type": "string", "enum": ["list", "count", "next", "free", "pending", "number", "person_work", "item_question"]},
            "who": {"type": "string"}, "what": {"type": "string"}, "target": {"type": "string"}, "day": {"type": "string"},
            "ask": {"type": "string", "enum": ["when", "with", "about", ""]}}, "required": ["intent"]}},
    },
    # "say" is required (10 Dec 2026: "Hi" came back as {"intent": "chat"} with no reply and went to the full brain for
    # 8.7 s): an empty string for every other intent costs three tokens.
    "required": ["intent", "say"],
}

PROMPT = """You read ONE sentence said to JARVIS, an office assistant, and return only a JSON object. The sentence may be Hindi, English or Hinglish, with phone spellings (kl = kal, bje = baje, kro = karo, h = hai, k = ke).
Copy names, time words and item words as said, in Latin letters. Never invent a name, a time, an item or a number. When unsure, intent "other".

intent:
- meeting: fix a meeting or a call with someone. who, when, kind (meeting or call)
- work: give a task to a team member. who, what (the work), when (if said)
- remind: remind the speaker himself. what, when
- whatsapp: send a WhatsApp or message. who (a name or the number as said), what (the exact words to send), when (if said)
- done: an existing item is finished. target
- cancel: cancel or delete an existing item. target
- move: change the time or day of an existing item. target, when
- item_question: when / with whom / about what is an existing item. target, ask (when, with or about)
- number: someone's phone number. who
- person_work: a person's pending work. who
- list: what is on a day. day, what (meetings, tasks, calls or all)
- count: how many on a day. day, what (meetings, tasks, calls or all)
- next: the next meeting
- free: free time. day ("abhi" for right now)
- pending: what is pending or late
- plan: show today's plan
- team: show the team or staff list
- chat: a greeting, small talk, thanks. say = JARVIS's own short warm reply in the speaker's language (Devanagari for Hindi or Hinglish) — an answer, never the speaker's words repeated
- other: anything else: an opinion, an analysis, several different things at once, a question about the past, unclear words
Small talk before a request ("main bhi theek hun, ...") is not the request: read the request. "How many and at what time" about one day is one list.
Two or three QUESTIONS in one sentence: the first in the main fields, the others in "also" (list, count, next, free, pending, number, person_work, item_question only). A change together with anything else: intent "other".

who = the person's name only, nothing after it ("aakash k satg meeting" -> who "aakash"; "Sharma ji ke saath" -> who "Sharma ji").
say = "" for every intent except chat.
target = the words that name the item ("Demat", "Sharma ji wali meeting"), or "isko" when the sentence points at the item just discussed (isko, ye, wo meeting, jo abhi rakhi).
day = aaj, kal, parso, a weekday, "is hafte", "agle hafte" or a month name.

Examples:
"kl 4 bje sharma ji k saath call rkh do" -> {"intent":"meeting","who":"sharma ji","when":"kal 4 baje","kind":"call"}
"Nikki ko kal tak GST file karne ka bolo" -> {"intent":"work","who":"Nikki","what":"GST file karna","when":"kal tak"}
"usko parso 11 baje kar do" -> {"intent":"move","target":"isko","when":"parso 11 baje"}
"Mansi ke kitne kaam baaki hain" -> {"intent":"person_work","who":"Mansi"}
"Mehta ji ko whatsapp pe bol do ki file aa gayi" -> {"intent":"whatsapp","who":"Mehta ji","what":"file aa gayi"}
"kaise ho tum" -> {"intent":"chat","say":"मैं ठीक हूँ सर, आप कैसे हैं?"}
"main bhi theek hun, meri kal kitni meeting hai aur kis time, detail mein batao" -> {"intent":"list","day":"kal","what":"meetings"}
"Mansi ka kaam dekh ke batao sabse zaroori kya hai aur kyun" -> {"intent":"other"}
"Aakash ka number batao aur Nikki ke pending kaam bhi" -> {"intent":"number","who":"Aakash","also":[{"intent":"person_work","who":"Nikki"}]}
"aaj kya kya hai aur kal kitni meetings hain" -> {"intent":"list","day":"aaj","what":"all","also":[{"intent":"count","day":"kal","what":"meetings"}]}
"Sharma ji wali meeting kab hai aur kiske saath hai Verma ji wali" -> {"intent":"item_question","target":"Sharma ji","ask":"when","also":[{"intent":"item_question","target":"Verma ji","ask":"with"}]}
"Okay kl subah 10 bje ki mansi k saath meeting schedule kro" -> {"intent":"meeting","who":"mansi","when":"kal subah 10 baje","kind":"meeting"}
"7404119892 is number pr watsapp kro hi" -> {"intent":"whatsapp","who":"7404119892","what":"hi"}
"Aakash k pass hi ka whatsap bhrjo" -> {"intent":"whatsapp","who":"Aakash","what":"hi"}
"Ok mansi ko kl subah 12:30 bje aane ka task behjo" -> {"intent":"work","who":"mansi","what":"aane","when":"kal subah 12:30 baje"}
"Ankur sir ka number btao" -> {"intent":"number","who":"Ankur"}
"To kal 10 bje kiske saath meeting h" -> {"intent":"list","day":"kal","what":"meetings"}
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
_WHAT = {"meetings": "meetings", "meeting": "meetings", "tasks": "kaam", "task": "kaam", "kaam": "kaam", "calls": "calls", "call": "calls"}
_PRONOUN_TARGET = re.compile(r"^(?:isko|ise|ye|yeh|usko|use|wo|woh|this|that|it|इसको|इसे|ये|यह|उसको|उसे|वो)$", re.IGNORECASE)
_WRITES = ("meeting", "work", "remind", "whatsapp", "done", "cancel", "move")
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
    """The draft for a sentence the reader understood and the lanes then did; None for the full brain."""
    if not enabled() or not (said or "").strip():
        return None
    from . import lanes  # noqa: PLC0415 — lanes builds on this module's neighbours
    asked = lanes.open_ask(user)
    if asked is not None and asked.kind != "clash":
        return None  # a which-one or a yes JARVIS waits on: the full brain reads the answer with the question in front of it
    started = monotonic()
    reading = _ask(said, user)
    secs = monotonic() - started
    if reading == _UNREACHABLE:
        # The model is out of reach (the Mac asleep, its tunnel down): the full brain would wait on it too. The honest
        # line now; the lanes (pure code) keep working all the while.
        return _line(user, said, include_private, "Sir, I can't reach the model right now. Please say it again in a moment.",
                     "अभी मॉडल से जुड़ नहीं पा रहा। थोड़ी देर में फिर बोलिए।", "unreachable")
    if reading is None:
        return None
    intent = reading.get("intent")
    slots = {k: _clean(reading.get(k)) for k in ("who", "what", "when", "target", "day", "kind", "ask")}
    slots["who"] = _bare_name(slots["who"])
    slots["say"] = " ".join(str(reading.get("say") or "").split())[:300]  # a reply keeps its question mark
    stats = dict(LAST)
    log.info("reader: %r -> %s %s in %.1f s (prompt %s, cached %s, out %s)", " ".join(said.split())[:100], intent,
             {k: v for k, v in slots.items() if v and k != "say"}, secs, stats.get("prompt_tokens"), stats.get("cached_tokens"), stats.get("output_tokens"))
    if intent == "chat":
        if asked is not None:
            return None  # a clash question is open: an answer that is not "haan" / "nahi" is the full brain's to read
        return _chat(user, said, slots["say"], include_private)
    why = _doubt(intent, slots, said)
    if why:
        log.info("reader: %s for %r — the full brain reads it", why, " ".join(said.split())[:80])
        return None
    sentence = canonical(intent, slots)
    if not sentence:
        return None
    also = [a for a in (reading.get("also") or []) if isinstance(a, dict)][:2]
    if also:
        return _several(user, said, include_private, intent, slots, also, started)
    from . import act  # noqa: PLC0415 — act builds on this module's neighbours
    token = act.HEARD.set(" ".join(said.split()))  # the thread keeps his words, not the lane's
    try:
        draft = lanes.try_lanes(user, sentence, include_private)
    finally:
        act.HEARD.reset(token)
    if draft is None:
        log.info("reader: the lanes stepped aside for %r (read as %r) — the full brain reads it", " ".join(said.split())[:80], sentence)
        return None
    draft["engine"] = "reader"
    log.info("reader: %r done as %r in %.1f s", " ".join(said.split())[:80], sentence, monotonic() - started)
    return draft


_READS = ("list", "count", "next", "free", "pending", "number", "person_work", "item_question")
_CLAUDE_CLIENT: dict = {}


LAST: dict = {}  # the last call's tokens, for the log: prompt (all read), cached (of those), out


def _ask_claude(text: str, user=None):
    """The reader's one call on Claude: the prompt cached for an hour, the reading constrained to the schema, low
    effort, and no thinking on Sonnet 5.5 (a reading needs none; it is the time and the cost of the call)."""
    from . import ai_usage, brains  # noqa: PLC0415
    from .models import AiUsage  # noqa: PLC0415
    model = settings.JARVIS_READER_MODEL
    client = _CLAUDE_CLIENT.get("client")
    if client is None:
        client = _CLAUDE_CLIENT["client"] = brains.client(TIMEOUT_SECONDS)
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


def _several(user, said: str, include_private: bool, intent: str, slots: dict, also: list, started: float) -> dict | None:
    """Two or three questions in one sentence ("Aakash ka number batao aur Nikki ke pending kaam bhi"): each read by
    code through its lane, one reply made of their lines, one exchange in the thread. Questions only: a reading that
    mixes in a change, or any part a check or a lane refuses, goes to the full brain whole."""
    parts = [(intent, slots)]
    for a in also:
        s = {k: _clean(a.get(k)) for k in ("who", "what", "when", "target", "day", "kind", "ask")}
        s["who"], s["say"] = _bare_name(s["who"]), ""
        parts.append((str(a.get("intent") or ""), s))
    sentences = []
    for part_intent, part in parts:
        if part_intent not in _READS:
            log.info("reader: several parts with a change among them (%s) — the full brain reads it", part_intent)
            return None
        why = _doubt(part_intent, part, said)
        sentence = canonical(part_intent, part)
        if why or not sentence:
            log.info("reader: one of several parts refused (%s: %s) — the full brain reads it", part_intent, why or "no sentence")
            return None
        sentences.append(sentence)
    from . import act, lanes  # noqa: PLC0415 — both build on this module's neighbours
    lines_en, lines_hi = [], []
    quiet = act.NO_RECORD.set(True)  # each part answers; the thread keeps the one exchange below
    try:
        for sentence in sentences:
            draft = lanes.try_lanes(user, sentence, include_private)
            if draft is None:
                log.info("reader: the lanes stepped aside for the part %r — the full brain reads it", sentence)
                return None
            en, hi = str(draft.get("reply_en") or ""), str(draft.get("reply_hi") or "")
            lines_en.append(en or hi)
            lines_hi.append(hi or en)
    finally:
        act.NO_RECORD.reset(quiet)
    draft = _line(user, said, include_private, " ".join(x for x in lines_en if x), " ".join(x for x in lines_hi if x), "several")
    log.info("reader: %r done as %s in %.1f s", " ".join(said.split())[:80], sentences, monotonic() - started)
    return draft


# ------------------------------------------------------------------------------------------------- the model's call
def _ask(said: str, user=None) -> dict | None:
    """The one call: the sentence alone (what "isko" points at is the lanes' to find, from the server's own record),
    with his phone's spellings read as the words they are ("cal" = kal, not the calendar)."""
    text = f"Said: {' '.join(hinglish.normalise(said).split())[:400]}"
    from . import brains  # noqa: PLC0415
    try:
        if brains.local():
            response = ollama.client(TIMEOUT_SECONDS).messages.create(
                model=ollama.model_name(), max_tokens=MAX_TOKENS, system=PROMPT, messages=[{"role": "user", "content": text}],
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}})
            LAST.update({k: ollama.LAST.get(k) for k in ("prompt_tokens", "cached_tokens", "output_tokens")})
        else:
            response = _ask_claude(text, user)
    except (anthropic.APITimeoutError, anthropic.APIConnectionError) as err:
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


def _doubt(intent: str, s: dict, said: str) -> str:
    """Why this reading is not to be done by code ("" when it is sound)."""
    if intent == "other":
        return "read as other"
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
             "number": ("who",), "person_work": ("who",), "list": ("day",), "count": ("day",), "free": ("day",)}.get(intent, ())
    missing = [k for k in needs if not s.get(k)]
    if missing:
        return "missing " + ", ".join(missing)
    if s["who"] and not re.fullmatch(r"\+?[\d\s-]{10,16}", s["who"]) and not _in_sentence(s["who"], said):
        return f"a person not in the sentence ({s['who']!r})"
    if s["who"] and re.fullmatch(r"\+?[\d\s-]{10,16}", s["who"]) and re.sub(r"\D", "", s["who"])[-10:] not in re.sub(r"\D", "", said):
        return "a number not in the sentence"
    if s["target"] and not _PRONOUN_TARGET.match(s["target"]) and not _in_sentence(s["target"], said):
        return f"an item not in the sentence ({s['target']!r})"
    if s["when"]:
        said_digits = set(_DIGITS.findall(plain))
        said_days = {d.lower() for d in _DAY_WORDS.findall(plain)}
        if not set(_DIGITS.findall(s["when"])) <= said_digits or not {d.lower() for d in _DAY_WORDS.findall(s["when"])} <= said_days:
            return f"a time not in the sentence ({s['when']!r})"
    if s["day"] and not _DAY.match(s["day"]):
        return f"a day word not understood ({s['day']!r})"
    if intent in ("work", "remind") and not _in_sentence(s["what"], said):
        return "work not in the sentence"
    if intent == "whatsapp" and not all(w in plain.lower() for w in _words(s["what"])[:6]):
        return "message words not in the sentence"
    return ""


# ------------------------------------------------------------------------------------------------- the lanes' sentence
def canonical(intent: str, s: dict) -> str:
    """The reading as the sentence the lanes know; "" when there is none."""
    who, what, when, target, day = s.get("who", ""), s.get("what", ""), s.get("when", ""), s.get("target", ""), s.get("day", "")
    pointer = bool(_PRONOUN_TARGET.match(target or ""))
    item = "isko" if pointer else f"{target} wali" if target and not re.search(r"\b(?:wali|wala|wale)$", target, re.IGNORECASE) else target
    what_kind = _WHAT.get((what or "").lower(), "")
    work = re.sub(r"(?:\s+(?:ka|ki|ke))?\s+task$", "", what or "")  # "report ka task" -> "report"
    out = {
        "meeting": f"{when} {who} ke saath {'call' if s.get('kind') == 'call' else 'meeting'} rakh do",
        "work": f"{who} ko {when} {work} ka task do",
        "remind": f"mujhe {when} {what} yaad dilana",
        "whatsapp": f"{when} {who} ko whatsapp karo ki {what}",
        "done": f"{'ye' if pointer else target} ho gaya",
        "cancel": f"{item} cancel kar do",
        "move": f"{'isko' if pointer else item} {when} kar do",
        "item_question": {"when": f"{'ye wali' if pointer else item} kab hai", "with": f"{'ye wali' if pointer else item} kiske saath hai",
                          "about": f"{'ye wali' if pointer else item} kis baare mein hai"}.get(s.get("ask", ""), ""),
        "number": f"{who} ka number kya hai",
        "person_work": f"{who} ke kaam pending kya hain",
        "list": f"{day} kya kya hai" if not what_kind else f"{day} ki {what_kind} kya hain",
        "count": f"{day} kitni {what_kind or 'meetings'} hain" if what_kind != "kaam" else f"{day} kitne kaam hain",
        "next": "agli meeting kab hai",
        "free": "abhi free hoon kya" if day.lower() in ("abhi", "अभी") else f"{day} free time kya hai",
        "pending": "kya kya pending hai",
        "plan": "aaj ka plan dikhao",
        "team": "meri team dikhao",
    }.get(intent, "")
    return " ".join(out.split())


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

