"""The task-management lanes (8 Dec 2026, his go: "task management is not a big thing; what I say or ask must be fast").

Everything he says to run his day is a closed set of shapes: put a meeting, move it, cancel it, mark it done, make it
longer or urgent, give work, remind, send a message, ask who with / when / what about, what is today, what is pending,
undo, show a list. Each shape is read here by pattern in a millisecond and done through the brain's OWN tools
(core/act.py: the same guard rails, versions, clash checks, undo) with a templated line — no model. The model reads
only a sentence no lane takes.

Entry: try_lanes(user, said) runs, in order, the clock and the lookups (core/quick.py), the orders (core/orders.py:
work for people, a reminder, a meeting, a WhatsApp, a contact) and the shapes here:

    done        "Appointment letters ho gaye", "Demat wala ho gaya", "Electricity bill bhar diya", "isko done kar do"
    cancel      "Verma ji wali cancel kar do", "usko hata do", "Sharma ji wali meeting delete kar do"
    move        "Demat wala 9 baje rakh do", "Electrician wala kal kar do", "FIM list wala Friday kar do",
                "use aaj 12 se 1 kar do", "isko 6 baje kar do", "Doctor wali call 6 baje kar do"
    longer      "Board meeting ko 2 ghante ka kar do"
    urgent      "ye kaam urgent hai", "isko urgent kar do"
    undo        "undo", "wapas karo"
    about       "kiske saath rakhi hai ye meeting", "Verma ji wali kab hai", "Sharma ji wali meeting kitne baje hai",
                "Mehta ji wali meeting kis baare mein hai"
    pending     "purane kitne task pending hain", "late kya kya hai", "kya pending hai"
    show        "aaj ka plan dikhao", "late wali list dikhao", "meri team dikhao", "is hafte ki report"

The item meant is the one in focus ("isko", "ye meeting", "jo abhi rakhi") from the brain's own references
(BrainRefs, the same "isko" the model reads), or the one open item whose title carries the words said ("Demat wala",
"Verma ji wali"); two matches become the brain's own which-one question (a PendingAsk, answered next turn), none
leaves the sentence to the model. A clash on a move becomes the brain's own clash question with its plan, so "haan"
next turn runs it exactly as it would for the model. Every lane records its exchange in the day's thread and sets the
focus, so the next sentence's "isko" means it, for the lanes and the model alike.
"""
import logging
import re

from . import orders, quick, services
from .models import BrainRefs, Kind, Priority

log = logging.getLogger("jarvis.lanes")

MAX_WORDS = 16
LISTED = 5

# ---------------------------------------------------------------------------------------------------- the words
_PRONOUN = re.compile(r"^(?:isko|ise|isi|iska|iski|iske|is|usko|use|usi|uska|uski|uske|us|ye|yeh|wo|woh|this|that|it|"
                      r"इसको|इसे|इसी|इसका|इसकी|इसके|इस|उसको|उसे|उसी|उसका|उसकी|उसके|उस|ये|यह|वो|वह)"
                      r"(?:\s+(?:wali|wala|wale|meeting|call|task|kaam|reminder|payment|वाली|वाला|वाले|मीटिंग|कॉल|टास्क|काम))*$", re.IGNORECASE)
_FOCUS_WORDS = re.compile(r"\b(?:abhi|just|last|pichhl[aie]|pichl[aie]|jo tumne|jo aapne|wali jo|ye wali|yeh wali|is wali|wo wali)\b|अभी|पिछल[ीा]|जो तुमने|जो आपने",
                          re.IGNORECASE)
_TARGET_TAIL = re.compile(r"(?:\s+(?:wali|wala|wale|वाली|वाला|वाले))?(?:\s+(?:meeting|call|task|kaam|reminder|payment|मीटिंग|कॉल|टास्क|काम))?"
                          r"(?:\s+(?:ko|ki|ka|को|की|का))?$", re.IGNORECASE)
_KIND_WORD = re.compile(r"\b(?:meeting|मीटिंग)\b|\b(?:call|कॉल)\b|\b(?:task|kaam|काम|टास्क)\b", re.IGNORECASE)

_DONE = re.compile(r"^(?P<target>.+?)\s+(?:ho ?gay[aie]|ho ?gy[aie]|kar diy[aie]|kar di|bhar diy[aie]|de diy[aie]|bhej diy[aie]|done|complete|"
                   r"completed|khatam|khatm|p[ou]+ra ho ?gay[aie]|nipat gay[aie]|finish|finished|हो ?गय[ाेी]|कर दिय[ाे]|कर दी|भर दिय[ाे]|पूरा हो ?गया|"
                   r"खत्म|done kar do|done karo|complete kar do|complete karo|डन कर दो)(?:\s+(?:hai|hain|h|है|हैं))?$", re.IGNORECASE)
_CANCEL = re.compile(r"^(?P<target>.+?)\s+(?:cancel kar do|cancel karo|cancel kar dena|cancel|hata do|hatao|hata dena|hata hi do|delete kar do|delete karo|"
                     r"delete|remove kar do|remove karo|remove|nikal do|nikaal do|kharij kar do|कैंसल कर दो|कैंसल करो|कैंसल|हटा दो|हटाओ|हटा ही दो|डिलीट कर दो|"
                     r"डिलीट करो|निकाल दो)$", re.IGNORECASE)
_MOVE_VERB = (r"(?:kar do|karo|kar dena|kardo|rakh do|rakho|rakh dena|rakhdo|shift kar do|shift karo|move kar do|move karo|daal do|dal do|"
              r"कर दो|करो|कर देना|रख दो|रखो|रख देना|शिफ्ट कर दो|मूव कर दो)")
_MOVE = re.compile(rf"^(?P<body>.+?)(?:\s+(?:pe|par|ko|पे|पर|को))?\s+(?P<verb>{_MOVE_VERB})$", re.IGNORECASE)
# "rakh do", "laga do", "fix karo", "set karo": a thing PLACED. With no reference to an item that exists (a pronoun, "wali",
# "wala", "… ko") that is a new item, never a move ("har Monday 10 baje staff review meeting rakh do").
_PLACE_VERB = re.compile(r"^(?:rakh|laga|fix|set|schedule|daal|dal|रख|लगा)", re.IGNORECASE)
_REFERENCE = re.compile(r"\b(?:wali|wala|wale)\b|वाली|वाला|वाले|(?:\s|^)(?:ko|को)$", re.IGNORECASE)
_REPEAT = re.compile(r"\b(?:har|every|roz|daily|weekly|monthly|hafte|mahine)\b|हर|रोज़|रोज|हफ्ते|महीने", re.IGNORECASE)
# A new thing described, not an item moved: "kal 3 baje Sharma ji ke saath follow-up meeting rakh do" is the model's (or
# the orders' meeting shape), never a move of the Sharma ji meeting that already exists.
_NEW_THING = re.compile(r"\b(?:ke saath|ke sath|ke sang|with|ka reminder|ki reminder|ka task|naya|nayi|new)\b|के साथ|के संग|नया|नई", re.IGNORECASE)
# Past tense and "given": questions the model reads with the thread ("Mansi ko kab diya tha").
_PAST_Q = re.compile(r"\b(?:diya|diye|di|bheja|bheji|bheje|assign|kiya|kiye|ki thi|tha|the|thi|hua|hui|hue)\b|दिया|दिये|भेजा|किया|था|थी|थे|हुआ|हुई|हुए", re.IGNORECASE)
_SPAN = re.compile(r"(?<!\d)(?P<a>\d{1,2})(?::(?P<am>\d{2}))?\s*(?:baje\s*)?(?:se|to|-|से)\s*(?P<b>\d{1,2})(?::(?P<bm>\d{2}))?\s*(?:baje|बजे)?(?!\d)", re.IGNORECASE)
_LONGER = re.compile(r"^(?P<target>.+?)\s+(?P<n>\d+|ek|do|teen|char|dedh|dhai|aadh[ae]|आधे|एक|दो|तीन|डेढ़|ढाई)\s*(?P<unit>ghante|ghanta|ghanton|hours?|hrs?|minute|minutes|min|mins|"
                     r"घंटे|घंटा|मिनट)\s*(?:ka|ki|की|का)\s+(?:kar do|karo|kar dena|rakh do|rakho|कर दो|करो|रख दो)$", re.IGNORECASE)
_URGENT = re.compile(r"^(?P<target>.+?)\s+(?:urgent|zaroori|zaruri|important|high priority|अर्जेंट|ज़रूरी|जरूरी)\s*(?:hai|h|है|kar do|karo|mark kar do|mark karo|कर दो|करो)$",
                     re.IGNORECASE)
_UNDO = re.compile(r"^(?:undo|undo kar do|undo karo|wapas karo|wapas kar do|wapas lo|wapas le lo|pehle jaisa kar do|revert|revert kar do|"
                   r"अनडू|वापस करो|वापस कर दो|वापस लो|पहले जैसा कर दो)$", re.IGNORECASE)
# The conversation is over: the fixed engine's own "end" (the phone rests the line), no model.
_END = re.compile(r"^(?:bas|bus|bas bas|thank you|thanks|thank u|thankyou|shukriya|dhanyavad|dhanyawad|bye|ok bye|okay bye|bye bye|"
                  r"theek hai bas|thik hai bas|bas thank you|thank you bas|thanks bas|chalo bas|bas itna hi|itna hi|"
                  r"बस|बस बस|थैंक यू|थैंक्स|शुक्रिया|धन्यवाद|बाय|ठीक है बस|बस इतना ही|इतना ही)[.!]*$", re.IGNORECASE)

_Q_WHEN = re.compile(r"\b(?:kab hai|kab ki hai|kab ko hai|kab|kitne baje hai|kitne baje ki hai|kitne baje|kis time hai|kis time|kis din hai|kis din|"
                     r"what time|when)\b|कब है|कब|कितने बजे|किस टाइम|किस दिन", re.IGNORECASE)
_Q_WITH = re.compile(r"\b(?:kiske saath|kis ke saath|kiske sath|kis ke sath|kiske sang|with whom|who with|kis se|kisse)\b|किसके साथ|किस से|किससे", re.IGNORECASE)
_Q_ABOUT = re.compile(r"\b(?:kis baare mein|kis baare me|kis bare mein|kis bare me|kis baare|kis bare|kya baat hai|kis liye hai|kis liye|about what|what about|"
                      r"kya hai)\b|किस बारे में|किस बारे|क्या बात है|किस लिए", re.IGNORECASE)
_Q_TAIL = re.compile(r"\b(?:rakhi hai|rakhi h|rakhi|rakha hai|rakha|hai|hain|h|thi|tha|ki hai|ka hai|ye|yeh|wo|woh|jo|tumne|aapne|abhi|just|now|is|it|that|this|the)\b"
                     r"|रखी है|रखी|रखा है|रखा|है|हैं|थी|था|ये|यह|वो|वह|जो|तुमने|आपने|अभी", re.IGNORECASE)

_PENDING = [
    re.compile(r"^(?:purane|puraane|old|pichhle|pichle|late|pending|baaki|baki|bache hue|bache|पुराने|पिछले|लेट|पेंडिंग|बाकी|बचे हुए)\s*(?:wale|wali|वाले|वाली)?\s*"
               r"(?:kitne|kitni|kitna|kya kya|kya|kaun se|konse|kaunse|कितने|कितनी|क्या क्या|क्या|कौन से)?\s*(?:task|tasks|kaam|cheezein|items?|टास्क|काम|चीज़ें)?\s*"
               r"(?:pending|late|baaki|baki|reh gaye|reh gaya|rah gaye|bache|बाकी|पेंडिंग|रह गए|रह गया|बचे)?\s*(?:hain|hai|h|हैं|है)?$", re.IGNORECASE),
    re.compile(r"^(?:kya|kya kya|kitne|kitna|kaun se|konse|क्या|क्या क्या|कितने|कौन से)\s*(?:task|tasks|kaam|टास्क|काम)?\s*(?:pending|late|baaki|baki|reh gaye|reh gaya|"
               r"पेंडिंग|लेट|बाकी|रह गए|रह गया)\s*(?:hain|hai|h|हैं|है)?$", re.IGNORECASE),
    re.compile(r"^(?:what(?:s| is)?|which|how many)\s*(?:tasks?|items?|things?)?\s*(?:are|is)?\s*(?:still)?\s*(?:pending|late|overdue|left)(?:\s+from (?:before|earlier))?$", re.IGNORECASE),
]
_SHOW = [
    (re.compile(r"^(?:aaj|आज|today)\s*(?:ka|ki|का|की|'?s)?\s*(?:plan|schedule|list|program|पूरा प्लान|प्लान|शेड्यूल|लिस्ट)\s*(?:dikhao|dikha do|dikhana|show|dikhaiye|दिखाओ|दिखा दो|दिखाइए)$", re.IGNORECASE), "today"),
    (re.compile(r"^(?:show|dikhao|दिखाओ)\s*(?:me\s*)?(?:today'?s|aaj ka|आज का)\s*(?:plan|schedule|list)$", re.IGNORECASE), "today"),
    (re.compile(r"^(?:late|पेंडिंग|pending|लेट|purane|पुराने)\s*(?:wali|wale|वाली|वाले)?\s*(?:list|लिस्ट|tasks?|items?|kaam)?\s*(?:dikhao|dikha do|dikhana|show|दिखाओ|दिखा दो)$", re.IGNORECASE), "late"),
    (re.compile(r"^(?:meri|mera|my|मेरी|मेरा)?\s*(?:team|staff|टीम|स्टाफ|स्टाफ़)\s*(?:list|लिस्ट)?\s*(?:dikhao|dikha do|dikhana|show|दिखाओ|दिखा दो)$", re.IGNORECASE), "people"),
    (re.compile(r"^(?:is|iss|this|इस)\s*(?:hafte|week|हफ्ते|हफ़्ते|सप्ताह)\s*(?:ki|ka|की|का)?\s*(?:report|plan|schedule|list|रिपोर्ट|प्लान)(?:\s*(?:dikhao|dikha do|show|दिखाओ|दिखा दो|batao))?$", re.IGNORECASE), "week"),
    (re.compile(r"^(?:week|weekly|hafte ki|हफ्ते की)\s*(?:report|रिपोर्ट)$", re.IGNORECASE), "week"),
    (re.compile(r"^(?:upcoming|aane wale|आने वाले)\s*(?:tasks?|kaam|काम|items?)?\s*(?:dikhao|dikha do|show|दिखाओ)$", re.IGNORECASE), "upcoming"),
]
_HOURS_WORD = {"ek": 1, "do": 2, "teen": 3, "char": 4, "dedh": 1.5, "dhai": 2.5, "aadha": 0.5, "aadhe": 0.5, "आधे": 0.5, "एक": 1, "दो": 2, "तीन": 3, "डेढ़": 1.5, "ढाई": 2.5}


# ---------------------------------------------------------------------------------------------------- the entry
def try_lanes(user, said: str, include_private: bool = True) -> dict | None:
    """The draft for a sentence a lane answers, or None (the model reads it then). Nothing written when None."""
    draft = quick.answer(user, said, include_private)
    if draft is None:
        draft = orders.try_order(user, said, include_private)
    if draft is None:
        draft = try_task(user, said, include_private)
    return draft


def try_task(user, said: str, include_private: bool = True) -> dict | None:
    """The shapes of this module; None when the sentence is not one of them or the item meant is not clear."""
    s = orders._plain(said)  # noqa: SLF001 — the same leading and trailing words stripped
    if not s or len(s.split()) > MAX_WORDS:
        return None
    try:
        if _END.match(" ".join(re.sub(r"[,.!।]", " ", s).split())):  # "Thank you, bas."
            return _end(user, said, include_private)
        if _UNDO.match(s):
            return _run(user, said, include_private, "undo", lambda t, act: act._undo(t, {}))  # noqa: SLF001
        for pattern, kind in _SHOW:
            if pattern.match(s):
                return _show(user, said, include_private, kind)
        if any(p.match(s) for p in _PENDING):
            return _pending(user, said, include_private)
        m = _LONGER.match(s)
        if m:
            return _longer(user, said, include_private, m)
        m = _URGENT.match(s)
        if m:
            return _urgent(user, said, include_private, m.group("target"))
        m = _DONE.match(s)
        if m:
            return _done(user, said, include_private, m.group("target"))
        m = _CANCEL.match(s)
        if m:
            return _cancel(user, said, include_private, m.group("target"))
        m = _MOVE.match(s)
        if m and not _NEW_THING.search(s) and not _REPEAT.search(s):
            return _move(user, said, include_private, m.group("body"), m.group("verb"))
        if len(s.split()) <= 12 and not _PAST_Q.search(s):
            return _about(user, said, include_private, s)
        return None
    except Exception:  # noqa: BLE001 — a lane that breaks is a lane that steps aside; the model reads the sentence
        log.exception("task lane failed for %r", said[:80])
        return None


# ---------------------------------------------------------------------------------------------------- the item meant
def _focus(user) -> dict | None:
    state = BrainRefs.objects.filter(user=user).first()
    return state.focus if state and isinstance(state.focus, dict) and state.focus.get("id") else None


def _open_items(t) -> list[dict]:
    dash = t.facts.dash
    return [i for key in ("overdue", "today", "upcoming", "anytime") for i in (dash.get(key) or []) if t.facts.keep(i)]


def _target(t, text: str) -> tuple[dict | None, list[dict], str]:
    """(the one item meant, the candidates when several, the words that named it): a pronoun means the item in focus;
    words mean the open item whose title carries them. (None, [], words) when nothing fits."""
    words = " ".join((text or "").split())
    words = _TARGET_TAIL.sub("", words).strip() or words
    if not words:
        return None, [], ""
    if _PRONOUN.match(words) or _FOCUS_WORDS.search(words):
        f = _focus(t.user)
        item = t.item(f["id"]) if f else None
        return (_seen(t, item), [], words) if item else (None, [], words)
    low = words.lower()
    kind = Kind.MEETING if re.search(r"\b(?:meeting|मीटिंग)\b", low) else Kind.CALL if re.search(r"\b(?:call|कॉल)\b", low) else ""
    bare = _KIND_WORD.sub(" ", words)
    bare = re.sub(r"\b(?:wali|wala|wale|ji|sahab|sir)\b|वाली|वाला|वाले|जी", " ", bare, flags=re.IGNORECASE)
    bare = " ".join(bare.split())
    if not bare:
        return None, [], words
    from . import assistant  # noqa: PLC0415 — assistant builds on this module's neighbours
    matches = assistant._match_items(bare, _open_items(t))  # noqa: SLF001 — the engine's own matcher, by the title's words
    if kind:
        narrowed = [m for m in matches if m.get("kind") == kind]
        matches = narrowed or matches
    # Every real word said (four letters or more) must be in the title: "QTC Developer2 ka number" is not the "Q4 numbers"
    # meeting, "staff review meeting" is not the attendance-sheet task. A lane never acts on the wrong item; with no real
    # word at all ("aaj 12 baje") there is nothing to match.
    strong = [w for w in re.findall(r"[a-z0-9ऀ-ॿ]+", bare.lower()) if len(w) >= 4]
    if not strong:
        return None, [], words
    matches = [m for m in matches if all(w in str(m.get("title") or "").lower() for w in strong)]
    if len(matches) == 1:
        item = t.item(matches[0]["id"])
        return (_seen(t, item), [], words) if item else (None, [], words)
    return None, matches[:5], words


def _seen(t, item: dict) -> dict:
    """The lane found the item in the database this very moment: the brain's tools take it as seen at this version
    (they refuse an item the thread has not seen, so the model never acts on an old picture)."""
    if item.get("version") is not None:
        t.shown[str(item["id"])] = int(item["version"])
    return item


def _title(item: dict) -> str:
    return str(item.get("title") or "")[:80]


# ---------------------------------------------------------------------------------------------------- doing and saying
def _turn(user, said: str, include_private: bool):
    """A turn of the brain's own kind, as act._run opens one: the references row and the open question loaded, so the
    lane's bookkeeping (the focus, a clash's plan, a question closed by a change) is the brain's bookkeeping."""
    from . import act  # noqa: PLC0415 — act builds on this module's neighbours
    t = act._Turn(user, " ".join(said.split()), include_private, None, None, "")  # noqa: SLF001
    t.state = BrainRefs.objects.filter(user=user).first()
    act._load_ask(t)  # noqa: SLF001
    return act, t


def _finish(act, t, user, said: str, en: str, hi: str, name: str, about: list | None = None, ask: dict | None = None, show: str = "") -> dict:
    """The lane's draft, with the brain's own bookkeeping: the thread, the focus, an open question's plan, the state."""
    data: dict = {"say_en": en, "say_hi": hi, "about": [str(x) for x in (about or [])], "show": show, "show_params": {}, "learned": ""}
    if ask:
        data["ask"] = ask
    try:
        act._settle_asks(t, data)  # noqa: SLF001 — a clash or a which-one this turn ended on becomes the open question
        act._save_state(t, data)   # noqa: SLF001 — the focus: what was changed or spoken about
    except Exception:  # noqa: BLE001 — the change stands even when the bookkeeping fails
        log.exception("task lane %s: the state could not be saved", name)
    draft = act._finish(t, data, "lane")  # noqa: SLF001
    draft["engine"] = "lane"
    try:
        from . import evidence  # noqa: PLC0415
        act.record_exchange(user, said, en, hi)
        if t.writes:
            act.forget_answers(user)
            evidence.forget(user)
    except Exception:  # noqa: BLE001
        log.exception("task lane %s could not be recorded", name)
    log.info("task lane %s: %r -> %r", name, said[:80], (hi or en)[:100])
    return draft


def _run(user, said: str, include_private: bool, name: str, do) -> dict | None:
    """A tool of the brain run for the lane; its own line when it gave one."""
    act, t = _turn(user, said, include_private)
    facts = do(t, act)
    if not isinstance(facts, dict) or facts.get("done") is not True:
        log.info("task lane %s stepped aside: %s", name, (facts or {}).get("error") if isinstance(facts, dict) else "no facts")
        return None
    en, hi = str(facts.get("said") or "").strip(), str(facts.get("said_hi") or "").strip()
    if not (en or hi):
        en, hi = "Done.", "हो गया।"
    return _finish(act, t, user, said, en, hi, name)


def _which_one(user, said: str, include_private: bool, words: str, tool: str, args: dict) -> dict | None:
    """Two or more items fit the words: the fixed engine's own which-one question (its candidates ride on the phone, and
    the next answer — "dono", "pehli", "Monday wali" — is read by the engine itself, no model). None when the engine
    found nothing to ask about either: the model reads the sentence."""
    from . import assistant, livevoice  # noqa: PLC0415 — both build on this module's neighbours
    form_name = {"cancel_items": "cancel_item", "complete_item": "complete", "move_item": "change", "edit_item": "change"}[tool]
    form: dict = {"which_words": words, "said": said}
    if tool == "move_item":
        form.update({"due_date": args.get("date") or "", "due_time": args.get("time") or "", "duration_minutes": args.get("minutes") or 0})
    elif tool == "edit_item":
        form.update({"duration_minutes": args.get("minutes") or 0, "priority": args.get("priority") or ""})
    cmd = livevoice.cmd_for(user, form_name, form)
    cmd.pop("_said", None)
    draft = assistant.build_draft(user, said, include_private=include_private, cmd=cmd, lanes=False)
    if not (draft.get("needs_clarification") or draft.get("booked")):
        return None
    log.info("task lane %s: the engine asks which one for %r", tool, said[:80])
    return draft


def _done(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "complete_item", {})
    if item is None:
        return None
    facts = act._complete_item(t, {"id": item["id"]})  # noqa: SLF001
    if facts.get("done") is not True:
        log.info("task lane done stepped aside: %s", facts.get("error") or facts.get("asked") or facts)
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Done: {title}.", f"हो गया: {title}।", "done", about=[item["id"]])


def _cancel(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "cancel_items", {})
    if item is None:
        return None
    facts = act._cancel_items(t, {"ids": [item["id"]]})  # noqa: SLF001
    if not facts.get("cancelled"):
        log.info("task lane cancel stepped aside: %s", facts.get("error") or facts.get("note") or facts)
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Cancelled: {title}. Say undo to bring it back.", f"{title} हटा दिया। वापस लाने के लिए undo बोलिए।", "cancel", about=[item["id"]])


def _span_of(mid: str) -> tuple[str, int] | None:
    """"12 se 1", "2 se 3:30": (HH:MM, minutes) read the office way (an hour under 8 is the afternoon)."""
    m = _SPAN.search(mid or "")
    if not m:
        return None
    a, b = int(m.group("a")), int(m.group("b"))
    am, bm = int(m.group("am") or 0), int(m.group("bm") or 0)
    if not (0 <= a <= 23 and 0 <= b <= 23 and am < 60 and bm < 60):
        return None
    if a < 8:
        a += 12
    if b < 8 or b < a % 12:
        b += 12
    if b <= a:
        b += 12 if b + 12 <= 23 else 0
    minutes = (b * 60 + bm) - (a * 60 + am)
    if minutes <= 0 or minutes > 12 * 60:
        return None
    return f"{a:02d}:{am:02d}", minutes


def _move(user, said: str, include_private: bool, body: str, verb: str) -> dict | None:
    """"Demat wala 9 baje rakh do", "use aaj 12 se 1 kar do", "Electrician wala kal kar do": the time words of the body
    are the new moment, the rest of it names the item."""
    from . import livevoice  # noqa: PLC0415 — livevoice imports this module's neighbours

    span = _span_of(body)
    when_words, target_text = orders.split_when(_SPAN.sub(" ", body) if span else body)
    if not target_text.strip():
        return None
    # The body as said, with the time words out: the reference ("… ko", "wali") is read there, before the edges are trimmed.
    said_target = orders._WHEN_PHRASE.sub(" ", _SPAN.sub(" ", body) if span else body).strip()  # noqa: SLF001
    referenced = bool(_PRONOUN.match(target_text.strip()) or _REFERENCE.search(said_target) or _FOCUS_WORDS.search(said_target))
    if _PLACE_VERB.match(verb) and not referenced:
        return None  # a thing placed, nothing pointed at: a new item, for the orders or the model
    read = livevoice.when_from_words(when_words) if when_words else {"due_date": "", "due_time": ""}
    d, tm = read["due_date"], read["due_time"]
    minutes = 0
    if span:
        tm, minutes = span
    if not (d or tm):
        return None
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    args = {k: v for k, v in (("date", d), ("time", tm), ("minutes", minutes)) if v}
    if several:
        return _which_one(user, said, include_private, words, "move_item", args)
    if item is None:
        return None
    if tm and not d:
        # A time alone on an item whose day is gone, or that has none: today ("Demat wala 9 baje rakh do" on a late task
        # must not land on yesterday 9 AM).
        b = t.facts.brief(item)
        on = (b.get("start") or "")[:10] or str(item.get("due_date") or "")
        if not on or on < t.facts.today.isoformat():
            args["date"] = t.facts.today.isoformat()
    facts = act._move_item(t, {"id": item["id"], **args})  # noqa: SLF001
    title = _title(item)
    if facts.get("clash"):
        return _clash_question(act, t, user, said, title, facts, "move")
    if facts.get("done") is not True:
        log.info("task lane move stepped aside: %s", facts.get("error") or facts.get("asked") or facts.get("changed") or facts)
        return None
    if minutes:
        edited = act._edit_item(t, {"id": item["id"], "minutes": minutes})  # noqa: SLF001 — "12 se 1": the length too
        if edited.get("done") is not True:
            log.info("task lane move: the length could not be set (%s)", edited.get("error"))
    when, when_hi = facts.get("when") or "", facts.get("when_hi") or ""
    return _finish(act, t, user, said, f"Done: {title}, {when}.", f"हो गया: {title}, {when_hi}।", "move", about=[item["id"]])


def _clash_question(act, t, user, said: str, title: str, facts: dict, name: str) -> dict:
    """A move or a new meeting ran into another: the brain's own clash question, its plan kept for next turn's "haan"."""
    address, address_hi = services.address_of(user), services.address_hi_of(user)
    blocker = (facts.get("clash") or [{}])[0]
    other, from_, to = str(blocker.get("title") or "another meeting"), str(blocker.get("from") or ""), str(blocker.get("to") or "")
    sug = facts.get("suggested") or {}
    if sug:
        en = f"{address}, {other} is {from_} to {to}. {title} at {sug.get('when') or ''} instead?"
        hi = f"{address_hi}, {from_} से {to} {other} है। {title} {sug.get('when_hi') or ''} रख दूँ?"
    else:
        en = f"{address}, {other} is {from_} to {to}; nothing else is free that day. Keep it there anyway?"
        hi = f"{address_hi}, {from_} से {to} {other} है, और उस दिन जगह नहीं है। फिर भी वहीं रखूँ?"
    return _finish(act, t, user, said, en, hi, name)


def _longer(user, said: str, include_private: bool, m) -> dict | None:
    n_raw, unit = m.group("n").lower(), m.group("unit").lower()
    n = _HOURS_WORD.get(n_raw)
    if n is None:
        try:
            n = float(n_raw)
        except ValueError:
            return None
    minutes = int(n * 60) if unit.startswith(("gh", "hour", "hr", "घं")) else int(n)
    if not 0 < minutes <= 1440:
        return None
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, m.group("target"))
    if several:
        return _which_one(user, said, include_private, words, "edit_item", {"minutes": minutes})
    if item is None:
        return None
    facts = act._edit_item(t, {"id": item["id"], "minutes": minutes})  # noqa: SLF001
    if facts.get("done") is not True:
        return None
    title = _title(item)
    h, mm = divmod(minutes, 60)
    length_en = f"{h} h {mm} min" if h and mm else f"{h} h" if h else f"{mm} min"
    length_hi = f"{h} घंटे {mm} मिनट" if h and mm else f"{h} घंटे" if h else f"{mm} मिनट"
    return _finish(act, t, user, said, f"Done: {title}, {length_en}.", f"हो गया: {title}, {length_hi}।", "longer", about=[item["id"]])


def _urgent(user, said: str, include_private: bool, target_text: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    item, several, words = _target(t, target_text)
    if several:
        return _which_one(user, said, include_private, words, "edit_item", {"priority": Priority.URGENT})
    if item is None:
        return None
    facts = act._edit_item(t, {"id": item["id"], "priority": Priority.URGENT})  # noqa: SLF001
    if facts.get("done") is not True:
        return None
    title = _title(item)
    return _finish(act, t, user, said, f"Done: {title} is urgent now.", f"हो गया: {title} अब urgent है।", "urgent", about=[item["id"]])


# ---------------------------------------------------------------------------------------------------- asking about one
def _about(user, said: str, include_private: bool, s: str) -> dict | None:
    """"Verma ji wali kab hai", "kiske saath rakhi hai ye meeting", "Mehta ji wali meeting kis baare mein hai"."""
    which = "with" if _Q_WITH.search(s) else "about" if _Q_ABOUT.search(s) else "when" if _Q_WHEN.search(s) else ""
    if not which:
        return None
    rest = {"with": _Q_WITH, "about": _Q_ABOUT, "when": _Q_WHEN}[which].sub(" ", s)
    rest = " ".join(_Q_TAIL.sub(" ", rest).split())
    act, t = _turn(user, said, include_private)
    if not rest or _PRONOUN.match(rest) or _FOCUS_WORDS.search(s):
        f = _focus(user)
        item = t.item(f["id"]) if f else None
        item = _seen(t, item) if item else None
        several: list = []
    else:
        item, several, _words = _target(t, rest)
    if several:
        rows = [t.facts.brief(m) for m in several[:4]]
        named_en = "; ".join(f"{b['title']}: {act._when(b['start'][:10], b['start'][11:])['when']}" if b.get("start") else b["title"] for b in rows)  # noqa: SLF001
        named_hi = "; ".join(f"{b['title']}: {act._when(b['start'][:10], b['start'][11:])['when_hi']}" if b.get("start") else b["title"] for b in rows)  # noqa: SLF001
        return _finish(act, t, user, said, f"{len(rows)}: {named_en}.", f"{len(rows)}: {named_hi}।", "about", about=[str(m["id"]) for m in several[:4]])
    if item is None:
        return None
    b = t.facts.brief(item)
    title = _title(item)
    when, when_hi = ("", "")
    if b.get("start"):
        labels = act._when(b["start"][:10], b["start"][11:])  # noqa: SLF001
        when, when_hi = labels["when"], labels["when_hi"]
    elif b.get("when"):
        when = when_hi = str(b["when"])
    if which == "with":
        who = str((item.get("assignee") or {}).get("staff_name") or "")
        en = f"{title}" + (f", with {who}" if who else "") + (f", {when}." if when else ".")
        hi = f"{title}" + (f", {who} के साथ" if who else "") + (f", {when_hi}।" if when_hi else "।")
    elif which == "about":
        notes = " ".join(str(item.get("notes") or item.get("description") or "").split())[:160]
        en = f"{title}" + (f": {notes}" if notes else "") + (f" ({when})." if when else ".")
        hi = f"{title}" + (f": {notes}" if notes else "") + (f" ({when_hi})।" if when_hi else "।")
    else:
        if not when:
            en, hi = f"{title} has no time yet.", f"{title} का अभी कोई समय नहीं है।"
        else:
            en, hi = f"{title}: {when}.", f"{title}: {when_hi}।"
    return _finish(act, t, user, said, en, hi, "about", about=[item["id"]])


def _end(user, said: str, include_private: bool) -> dict | None:
    """"Bas", "thank you": the engine's own end of the conversation (the phone rests the line on its "end" action)."""
    from . import assistant, livevoice  # noqa: PLC0415 — both build on this module's neighbours
    cmd = livevoice.cmd_for(user, "end", {"said": said})
    cmd.pop("_said", None)
    draft = assistant.build_draft(user, said, include_private=include_private, cmd=cmd, lanes=False)
    if draft.get("action") != "end":
        return None
    log.info("task lane end: %r", said[:40])
    return draft


# ---------------------------------------------------------------------------------------------------- lists and cards
def _pending(user, said: str, include_private: bool) -> dict:
    act, t = _turn(user, said, include_private)
    late = [t.facts.brief(i) for i in (t.facts.dash.get("overdue") or []) if t.facts.keep(i)]
    if not late:
        return _finish(act, t, user, said, "Nothing pending from earlier.", "पहले का कुछ pending नहीं है।", "pending")
    rows = late[:LISTED]
    parts_en = [b["title"] + (f" ({b['when']})" if b.get("when") else "") for b in rows]
    parts_hi = [b["title"] + (f" ({b['when']})" if b.get("when") else "") for b in rows]
    more = len(late) - len(rows)
    en = f"{len(late)} pending from earlier: " + ", ".join(parts_en) + (f", and {more} more." if more else ".")
    hi = f"पहले के {len(late)} pending हैं: " + ", ".join(parts_hi) + (f", और {more}।" if more else "।")
    t.list_ids = [str(b["id"]) for b in late]
    return _finish(act, t, user, said, en, hi, "pending", about=[str(b["id"]) for b in rows])


def _show(user, said: str, include_private: bool, kind: str) -> dict | None:
    act, t = _turn(user, said, include_private)
    draft = _finish(act, t, user, said, "Here it is.", "ये रही।", "show", show=kind)
    if not draft.get("view"):
        return None  # the card could not be built: the model's
    return draft
