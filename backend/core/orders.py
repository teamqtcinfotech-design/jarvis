"""Orders Django does itself, with no model (3 Dec 2026): the common shapes of an order, read by pattern and done
through the fixed engine's own forms and checks, exactly as the brain's tools would do them. The brain's round
(4–9 s) is spent only when the sentence is not one of these shapes, or when a check fails: a name that is not exactly
one person, a time that does not parse, a clash, a card the engine wants to ask about. Then the sentence goes on to
the brain untouched, and nothing has been written.

    give_work   "Nikki ko kal subah office aane ka task do", "Nikki ko task do ki report bhej de",
                "Mansi ko kal subah 10 baje meeting ke liye mere office aana hai"
    remind_me   "mujhe 5 baje Sharma ji ko call karne ka yaad dilana", "kal subah report ka reminder laga do"
    set_meeting "kal 10 baje Sharma ji ke saath meeting rakh do"
    whatsapp    "Nikki ko WhatsApp karo ki kal 10 baje aa jana", "kal subah 9 baje Nikki ko WhatsApp karna ki …"
    contact     "Aakash ka number 98765 43210 hai", "ye number Aakash ke naam se save kar do"

The time words are the server's reading (core/livevoice.when_from_words), never guessed; the people are resolved by
the engine (a team member, the staff directory, a contact), never by these patterns alone. What is done here goes into
the day's thread (act.record_exchange) and becomes the focus, so "usko cancel kar do" next means it.
"""
import logging
import re

from . import hinglish, services

log = logging.getLogger("jarvis.orders")

_LEAD = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|ji|sir|jarvis|billy|toh|to|accha|achha|aur|and|please|theek hai|thik hai|thik h|haan|haan ji|"
                   r"zara|ab|जी|सर|तो|अच्छा|ठीक है|हाँ|हां|ज़रा|जरा|अब)(?![A-Za-z])\s*[,]?\s*)+", re.IGNORECASE)  # whole words: "Okay" is not "Ok" + "ay"
_TAIL = re.compile(r"(?:[\s,]+(?:please|na|zara|sir|bhai|yaar|ab|abhi|जरा|ज़रा|सर|भाई|अब|अभी))+[\s.!।]*$", re.IGNORECASE)  # a whole word: "jana" keeps its "na"

_NAME = r"[A-Za-zऀ-ॿ][A-Za-zऀ-ॿ.'-]*"
_PERSON = rf"{_NAME}(?:\s+{_NAME}){{0,2}}"
_WHO = rf"(?P<who>{_PERSON}(?:\s*(?:,|\baur\b|\band\b|&|और)\s*{_PERSON})*)"
# Words that are never a name here: pronouns, groups, day words, the app's own words.
_NOT_A_NAME = {"mujhe", "mere", "meri", "mera", "main", "mai", "me", "my", "usko", "unko", "isko", "inko", "uska", "unka", "iska", "wo", "woh", "ye",
               "yeh", "sabko", "sab", "sabhi", "everyone", "all", "team", "staff", "office", "ghar", "aaj", "kal", "parso", "abhi", "subah",
               "shaam", "sham", "dopahar", "raat", "mujhko", "humko", "hum", "aap", "tum", "jarvis", "sir", "madam", "boss", "baje", "bje", "am", "pm",
               "मुझे", "मेरे", "मेरी", "मेरा", "मैं", "उसको", "उनको", "इसको", "इनको", "सबको", "सब", "सभी", "टीम", "स्टाफ", "ऑफिस", "आज", "कल",
               "परसों", "अभी", "सुबह", "शाम", "दोपहर", "रात", "हमको", "हम", "आप", "तुम", "जार्विस", "सर"}

# The time words of a sentence: a day, a part of the day, a clock time, a date, a weekday, a span from now.
_TIME_TOKEN = (r"(?:(?:subah|dopahar|shaam|sham|raat|morning|evening|afternoon|night|सुबह|दोपहर|शाम|रात)\s+\d{1,2}"
               r"(?![\d:]|\s*(?:baje|bje|am|pm|a\.m\.|p\.m\.|o'?clock|tarikh|tareekh|min|minute|minutes|ghante|ghanta|hour|hours|बजे|तारीख|मिनट|घंटे))|"
               # ^ "subah 10" is ten in the morning even without "baje" (4 Dec 2026: "kal subah 10 meeting ke liye" lost the 10)
               r"aaj|kal|parso|parson|subah|dopahar|shaam|sham|raat|today|tomorrow|tonight|morning|evening|afternoon|night|abhi|"
               r"(?:saadhe|sadhe|dedh|dhai|paune|sawa)\s*\d{1,2}(?:\s*(?:baje|bje))?|\d{1,2}(?::\d{2})?\s*(?:baje|bje|am|pm|a\.m\.|p\.m\.|o'?clock)|"
               r"\d{1,2}\s*(?:tarikh|tareekh)|(?:mon|tues|wednes|thurs|fri|satur|sun)day|somvar|mangalvar|budhvar|guruvar|shukravar|shanivar|ravivar|"
               r"(?:is|agle|agla|next|this)\s+(?:hafte|week|month|mahine|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
               r"\d+\s*(?:min|mins|minute|minutes|ghante|ghanta|hour|hours)\s*(?:baad|mein|me|ke baad|later)?|"
               r"आज|कल|परसों|सुबह|दोपहर|शाम|रात|अभी|\d{1,2}\s*बजे|\d{1,2}\s*तारीख|सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार)")
_WHEN_PHRASE = re.compile(rf"(?:(?<![A-Za-z0-9ऀ-ॿ])(?:(?:at|by|on|around|karib|lagbhag)\s+)?{_TIME_TOKEN}(?![A-Za-z0-9ऀ-ॿ])"
                          r"(?:\s+(?:ko|tak|se pehle|ke baad|को|तक|से पहले|के बाद))?\s*)+", re.IGNORECASE)
_EDGE = re.compile(r"^(?:ka|ki|ke|ko|ke liye|karne ka|karne ki|karne ke liye|wala|wali|ek|a|an|one|to|at|for|by|का|की|के|को|के लिए|करने का|करने की|वाला|वाली|एक)\s+|"
                   r"\s+(?:ka|ki|ke|ko|ke liye|karne ka|karne ki|karne ke liye|wala|wali|का|की|के|को|के लिए|करने का|करने की|वाला|वाली)$", re.IGNORECASE)

_TASK_VERB = (r"(?:task|kaam|work|टास्क|काम)\s+(?:do|de do|dedo|dena|de dena|dijiye|bhejo|bhej do|bhej dena|bhejna|assign karo|assign kar do|"
              r"दो|दे दो|देना|दे देना|दीजिए|भेजो|भेज दो|भेज देना)")
_GIVE = [
    re.compile(rf"^{_WHO}\s+(?:ko|को)\s+(?P<what>.+?)\s+(?:karne ka|karne ki|करने का|करने की)\s+{_TASK_VERB}$", re.IGNORECASE),
    re.compile(rf"^{_WHO}\s+(?:ko|को)\s+(?P<what>.+?)\s+(?:ka|ki|ke|का|की|के)\s+{_TASK_VERB}$", re.IGNORECASE),
    re.compile(rf"^{_WHO}\s+(?:ko|को)\s+{_TASK_VERB}\s+(?:ki|ke|कि|के)\s+(?P<what>.+)$", re.IGNORECASE),
    # "Mansi ko kal subah 10 baje meeting ke liye mere office aana hai" (4 Dec 2026): what someone HAS to do, said as a
    # plain fact with the verb left open ("aana", "karna", "bhejni") — the common way work is given in speech.
    re.compile(rf"^{_WHO}\s+(?:ko|को)\s+(?P<what>.+?[a-z](?:na|ni|ne)|.+?(?:ना|नी|ने))\s+(?:hai|hain|h|है|हैं)$", re.IGNORECASE),
]
_NOT_WORK = re.compile(r"\b(?:nahi|nahin|mat|bolna|kehna|batana|kahna|puchna|poochna|chutti|chhutti|leave)\b|नहीं|मत|बोलना|कहना|बताना|पूछना|छुट्टी",
                       re.IGNORECASE)  # a no, a tell, a leave: said about them, not work for them
_REMIND = [
    re.compile(r"^(?:mujhe|मुझे)?\s*(?P<rest>.+?)\s+(?:yaad dila(?:na| do| dena| dijiye|o)|remind kar(?:na| do| dena)|याद दिला(?:ना| दो| देना| दीजिए|ओ))$", re.IGNORECASE),
    re.compile(r"^(?:remind me|mujhe yaad dilana|मुझे याद दिलाना)\s+(?:to\s+|ki\s+|कि\s+)?(?P<rest>.+)$", re.IGNORECASE),
    re.compile(r"^(?P<rest>.+?)\s+(?:ka|ki|ke|का|की|के)\s+(?:reminder|रिमाइंडर)\s+(?:laga do|lagao|lagana|laga dena|set kar do|set karo|rakh do|लगा दो|लगाओ|लगाना|"
               r"सेट कर दो|रख दो)$", re.IGNORECASE),
]
# "kal 10 baje Sharma ji ke saath meeting rakh do": what comes before "ke saath" is the time words and the person, in any
# order; the words between "ke saath" and "meeting" may only be time words, and so may the words after the verb
# ("Aakash ke saath meeting schedule karo kal 10 baje", his phone, 10 Dec 2026).
_MEET_VERB = (r"(?:rakh do|rakho|rakh dena|rakhna|rakh lo|laga do|lagao|lagana|fix kar do|fix karo|fix karna|set kar do|set karo|"
              r"schedule kar do|schedule karo|schedule karna|schedule kar dena|book kar do|book karo|daal do|"
              r"रख दो|रखो|रख देना|रखना|लगा दो|लगाओ|फिक्स कर दो|सेट कर दो|शेड्यूल कर दो|शेड्यूल करो)")
_MEET = re.compile(rf"^(?P<pre>.+?)\s+(?:ke saath|ke sath|ke sang|के साथ|with)\s+(?P<mid>.*?)(?<![A-Za-zऀ-ॿ])(?P<kind>meeting|मीटिंग|call|कॉल)\s+"
                   rf"{_MEET_VERB}(?:\s+(?P<post>.+))?$", re.IGNORECASE)
# WhatsApp: the person (or a number said outright) and the words to send, in the shapes he uses (10 Dec 2026):
#   "kal subah 9 baje Nikki ko WhatsApp karna ki …"     "7404119892 par whatsapp karo hi"
#   "Aakash ke paas hi ka whatsapp bhejo"                "7404119892 par hi whatsapp karo"
#   "send whatsapp to Aakash: hi"                        "send hi to Aakash on whatsapp"
_WA_WORD = r"(?:whatsapp|व्हाट्सऐप|व्हाट्सएप|वॉट्सऐप|वाट्सअप)"
_WA_VERB = r"(?:karo|kar do|kar dena|karna|bhejo|bhej do|bhej dena|bhejna|bhej|likho|likh do|करो|कर दो|कर देना|करना|भेजो|भेज दो|भेज देना|भेज|लिखो|लिख दो)"
_WA_TO = r"(?P<pre>.+?)\s+(?:ko|ke paas|par|pe|को|के पास|पर|पे)"
_WA = [
    re.compile(rf"^{_WA_TO}\s+(?:(?:is|ye|yeh|इस|ये)?\s*(?:number|नंबर)\s+(?:par|pe|पर|पे)\s+)?{_WA_WORD}\s+(?:(?:pe|par|पर)\s+)?{_WA_VERB}\s+(?:ki|कि)?\s*(?P<text>.+)$", re.IGNORECASE),
    re.compile(rf"^{_WA_TO}\s+(?P<text>.+?)\s+(?:(?:ka|ki|wala|wali|का|की)\s+)?{_WA_WORD}(?:\s+(?:message|msg|मैसेज|मेसेज))?\s+{_WA_VERB}$", re.IGNORECASE),
    re.compile(rf"^(?:send\s+)?{_WA_WORD}(?:\s+(?:message|msg))?\s+to\s+(?P<pre>.+?)\s*(?::|\bsaying\b|\bthat\b|\bki\b)\s*(?P<text>.+)$", re.IGNORECASE),
    re.compile(rf"^send\s+(?P<text>.+?)\s+to\s+(?P<pre>.+?)\s+(?:on|via|by)\s+{_WA_WORD}$", re.IGNORECASE),
]
_NUM = r"(?P<num>\+?\d[\d\s-]{8,14}\d)"
_NUM_SAID = re.compile(r"^(?:(?:is|ye|yeh|इस|ये)\s+)?(?:(?:number|नंबर)\s+)?(?P<num>\+?\d[\d\s-]{8,14}\d)(?:\s+(?:is|ye|yeh|इस|ये))?(?:\s+(?:number|नंबर))?$", re.IGNORECASE)
_CONTACT = [
    re.compile(rf"^(?P<name>{_PERSON})\s+(?:ka|ki|का|की)\s+(?:number|नंबर|no\.?|phone|mobile)\s+{_NUM}\s*"
               r"(?:hai|है|save kar do|save karo|save karna|save kar lo|rakh lo|rakh do|note kar lo|सेव कर दो|सेव करो|रख लो|नोट कर लो)?$", re.IGNORECASE),
    re.compile(rf"^{_NUM}\s+(?P<name>{_PERSON})\s+(?:ka|ki|का|की)\s+(?:number|नंबर)\s+(?:hai|है)$", re.IGNORECASE),
    re.compile(rf"^(?:ye|yeh|is|ये|यह|इस)?\s*(?:number|नंबर)\s+{_NUM}\s+(?P<name>{_PERSON})\s+(?:ke naam se|ke name se|के नाम से)\s+(?:save|सेव)\s*"
               r"(?:kar do|karo|karna|kar lo|कर दो|करो|करना|कर लो)$", re.IGNORECASE),
    re.compile(rf"^(?P<name>{_PERSON})\s+(?:ka|ki|का|की)\s+(?:number|नंबर)\s+(?:save kar do|save karo|save karna|सेव कर दो|सेव करो)\s*:?\s*{_NUM}$", re.IGNORECASE),
]


def _plain(said: str) -> str:
    s = re.sub(r"[\"“”]", "", " ".join(hinglish.normalise(said or "").split()))  # "kl", "bje", "kro", "k saath": the words they are
    s = re.sub(r"(?<=\S)-(?=\S)", " ", s)  # "क्या-क्या", "follow-up": the recogniser's hyphen is a space (9 Dec 2026)
    s = re.sub(r"[?!]+$", "", s).strip()
    s = _LEAD.sub("", s).strip()
    s = _TAIL.sub("", s).strip()
    return s.rstrip(".।").strip()


def _names_of(who: str) -> list[str]:
    """The people named, each one a name and nothing else; [] when any of them is not a name."""
    out = []
    for raw in re.split(r"\s*(?:,|\baur\b|\band\b|&|और)\s*", who or ""):
        name = " ".join(raw.split())
        if not name:
            continue
        words = [w.lower() for w in re.findall(r"[A-Za-zऀ-ॿ]+", name)]
        if not words or any(w in _NOT_A_NAME for w in words) or not services.norm_person(name):
            return []
        out.append(name)
    return out[:6]


def split_when(text: str) -> tuple[str, str]:
    """(the time words, the rest) of a phrase: "kal subah mere office aane" -> ("kal subah", "mere office aane")."""
    found = [re.sub(r"^(?:at|by|on|around|karib|lagbhag)\s+", "", m.group(0).strip(), flags=re.IGNORECASE) for m in _WHEN_PHRASE.finditer(text or "")]
    rest = _WHEN_PHRASE.sub(" ", text or "")
    rest = " ".join(rest.split())
    for _ in range(3):
        rest = _EDGE.sub("", rest).strip()
    return " ".join(" ".join(found).split()), rest


def _stray(text: str) -> bool:
    """Words left over around a shape that are not time words: the sentence says more than the shape understands."""
    return bool(split_when(text)[1])


# ----------------------------------------------------------------------------------------------------------- the shapes
def read(said: str) -> tuple[str, dict] | None:
    """(form name, the form) for a sentence that is one of the shapes, or None. The form is what the brain's own tool
    would carry (core/livevoice.TOOLS), so the engine runs it exactly as it would for the model."""
    s = _plain(said)
    if not s or len(s.split()) > 24:
        return None
    for p in _CONTACT:
        m = p.match(s)
        if m and _names_of(m.group("name")):
            digits = re.sub(r"\D", "", m.group("num"))
            if len(digits) in (10, 12):
                return "save_contact", {"name": " ".join(m.group("name").split()), "phone": digits, "note": ""}
    for p in _WA:
        m = p.match(s)
        if not m:
            continue
        when, who = split_when(m.group("pre"))
        said_num = _NUM_SAID.match(who.strip())
        if said_num:
            digits = re.sub(r"\D", "", said_num.group("num"))
            to = [digits] if len(digits) in (10, 12) else []
        else:
            to = _names_of(who)
        text = m.group("text").strip().strip("\"'“”")
        if len(to) == 1 and text:
            return "send_whatsapp", {"to": to[0], "text": text, "when_words": when}
        return None
    for p in _GIVE:
        m = p.match(s)
        if not m:
            continue
        names = _names_of(m.group("who"))
        when, what = split_when(m.group("what"))
        if names and what and not re.search(r"\b(?:aur|and|phir|fir)\b|और|फिर", what) and not _NOT_WORK.search(what):
            return "give_work", {"items": [{"to": ", ".join(names), "what": what, "when_words": when, "kind": "TASK", "priority": "NORMAL",
                                            "notes": "", "due_date": "", "due_time": "", "in_minutes": 0}]}
        return None
    for p in _REMIND:
        m = p.match(s)
        if not m:
            continue
        when, what = split_when(m.group("rest"))
        what = re.sub(r"^(?:ki|कि)\s+", "", what).strip()
        if when and what and not re.search(r"\b(?:aur|and)\b|और", what):
            return "remind_me", {"what": what, "when_words": when, "due_date": "", "due_time": "", "in_minutes": 0, "repeat_words": ""}
        return None
    m = _MEET.match(s)
    if m:
        when_a, who = split_when(m.group("pre"))
        names = _names_of(who)
        when_b, stray_b = split_when(m.group("mid"))
        when_c, stray_c = split_when(m.group("post") or "")
        when = " ".join(x for x in (when_a, when_b, when_c) if x)
        if len(names) == 1 and when and not stray_b and not stray_c:
            kind = "CALL" if m.group("kind").lower() in ("call", "कॉल") else "MEETING"
            who = names[0]
            team = (services.find_people(who, exclude=None).get("people") or [])
            form = {"with_person": team[0].spoken_name if len(team) == 1 else "", "people": [] if len(team) == 1 else [who],
                    "title": "", "kind": kind, "duration_minutes": 0, "for_sir": False, "push_others": False, "repeat_words": "",
                    "when_words": when, "due_date": "", "due_time": "", "in_minutes": 0}
            return "set_meeting", form
        return None
    return None


def form_from_reading(intent: str, s: dict) -> tuple[str, dict] | None:
    """(form name, the form) for a change the reader understood (11 Dec 2026: the reading goes straight to the brain's
    own forms, never through a sentence made up for the patterns above). The same checks as the shapes: one person (or
    a number said outright), the work and its time words apart, no "nahi / mat", nothing joined with "aur". None when
    the reading is not one clean form: the full brain reads the sentence then."""
    who, what, when = (" ".join(str(s.get(k) or "").split()) for k in ("who", "what", "when"))
    if intent == "work":
        names = _names_of(who)
        what = re.sub(r"(?:\s+(?:ka|ki|ke|का|की|के))?\s+(?:task|kaam|टास्क|काम)$", "", what, flags=re.IGNORECASE).strip()
        when_in, what = split_when(what)
        when = " ".join(x for x in (when, when_in) if x)
        if not names or not what or re.search(r"\b(?:aur|and|phir|fir)\b|और|फिर", what) or _NOT_WORK.search(what):
            return None
        return "give_work", {"items": [{"to": ", ".join(names), "what": what, "when_words": when, "kind": "TASK", "priority": "NORMAL",
                                        "notes": "", "due_date": "", "due_time": "", "in_minutes": 0}]}
    if intent == "remind":
        what = re.sub(r"^(?:ki|कि)\s+", "", what).strip()
        if not (what and when) or re.search(r"\b(?:aur|and)\b|और", what):
            return None
        return "remind_me", {"what": what, "when_words": when, "due_date": "", "due_time": "", "in_minutes": 0, "repeat_words": ""}
    if intent == "whatsapp":
        said_num = _NUM_SAID.match(who)
        if said_num:
            digits = re.sub(r"\D", "", said_num.group("num"))
            to = [digits] if len(digits) in (10, 12) else []
        else:
            to = _names_of(who)
        if len(to) != 1 or not what:
            return None
        return "send_whatsapp", {"to": to[0], "text": what.strip().strip("\"'“”"), "when_words": when}
    if intent == "meeting":
        names = _names_of(who)
        if len(names) != 1 or not when:
            return None
        team = (services.find_people(names[0], exclude=None).get("people") or [])
        kind = "CALL" if str(s.get("kind") or "").lower() == "call" else "MEETING"
        return "set_meeting", {"with_person": team[0].spoken_name if len(team) == 1 else "", "people": [] if len(team) == 1 else [names[0]],
                               "title": "", "kind": kind, "duration_minutes": 0, "for_sir": False, "push_others": False, "repeat_words": "",
                               "when_words": when, "due_date": "", "due_time": "", "in_minutes": 0}
    return None


# ------------------------------------------------------------------------------------------------------------- doing it
_CLEAN_NOT = ("clash", "needs", "error", "ask", "card", "question")


def try_order(user, said: str, include_private: bool = True) -> dict | None:
    """The draft the phone and the voice line act on, for an order one of the shapes does cleanly; None when the
    sentence is not a shape or any check failed (nothing written then: the brain reads it)."""
    found = read(said)
    if not found:
        return None
    name, form = found
    return run_form(user, said, name, form, include_private)


FORM_NAMES = ("give_work", "remind_me", "set_meeting", "send_whatsapp", "save_contact", "send_message")
_SEND_NOW = ("give_work", "send_message")  # a clean list for the team goes at once; the rest save one thing


def run_form(user, said: str, name: str, form: dict, include_private: bool = True) -> dict | None:
    """One form, done through the engine with its checks (the lanes' forms, and the voice session's own forms filled
    by its backend model, core/live11.py): the draft when it was done cleanly, None when a check failed and nothing
    was written. A form that wrote something but left a question (a partial send) still returns its draft."""
    if name not in FORM_NAMES or not isinstance(form, dict):
        return None
    from . import act, evidence  # noqa: PLC0415 — act builds on this module's neighbours

    t = act._Turn(user, " ".join(said.split()), include_private, None, None, "")  # noqa: SLF001
    try:
        if name == "send_whatsapp":
            facts = act._send_whatsapp(t, form)  # noqa: SLF001
        elif name == "save_contact":
            facts = act._save_contact(t, form)  # noqa: SLF001
        else:
            facts = act._engine_draft(t, name, form, send_now=(name in _SEND_NOW))  # noqa: SLF001
    except Exception:  # noqa: BLE001 — a lane that breaks is a lane that steps aside
        log.exception("order lane %s failed", name)
        return None
    clean = isinstance(facts, dict) and facts.get("done") is True and not any(k in facts for k in _CLEAN_NOT) and t.draft is None
    said_en, said_hi = (str(facts.get("said") or "").strip(), str(facts.get("said_hi") or "").strip()) if isinstance(facts, dict) else ("", "")
    if not clean and not t.writes:
        log.info("order lane %s stepped aside for the brain: %s", name, (facts.get("needs") or facts.get("error") or facts.get("note") or "not clean")
                 if isinstance(facts, dict) else "no facts")
        return None
    if not (said_en or said_hi):
        said_en = "Done."
        said_hi = "हो गया।"
    draft = act._finish(t, {"say_en": said_en, "say_hi": said_hi, "about": []}, "lane")  # noqa: SLF001
    draft["engine"] = "lane"
    try:
        act.record_exchange(user, said, said_en, said_hi)
        ref = next((r for r in t.refs if r.get("type") in ("shared", "private") and r.get("id")), None)
        if ref:
            act.set_focus(user, str(ref["id"]), "private" if ref["type"] == "private" else "shared", t.label or "")
        act.forget_answers(user)
        evidence.forget(user)
    except Exception:  # noqa: BLE001 — the order stands even when the bookkeeping fails
        log.exception("order lane %s could not be recorded", name)
    log.info("order lane %s: %r -> %r", name, said[:80], (said_hi or said_en)[:100])
    return draft
