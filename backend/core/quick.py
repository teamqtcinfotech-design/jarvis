"""Questions the server answers without the brain (30 Nov 2026): the date, the day, the time — and, since 1 Dec 2026, a
person's number, the staff count, the next meeting, how many meetings or tasks a day holds, and whether he is free.

His test (30 Nov): "aaj kya tarikh hai" took the whole brain round (five to seven seconds) for a fact the server has in
hand. His ask (1 Dec): answers "amazingly fast", any way. These shapes are answered here in well under a second, in his
language, from the same lookups the brain would call (core/ask.py), and never reach the model. Only a sentence that is
nothing but the question matches: a word more ("Sharma ji ke saath kitni meetings", "uska number", "iske baad kya") is
the brain's, with the thread in front of it. What is answered here still goes into the day's thread
(act.record_exchange), so "usko WhatsApp karo" next knows who was meant.
"""
import logging
import re
from datetime import time, timedelta

from . import ask, hinglish, organise, scheduling, services
from . import timeutils as tu

log = logging.getLogger("jarvis.quick")

_LEAD = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|ji|sir|jarvis|billy|toh|to|accha|achha|aur|and|batao|bataiye|bata do|bata|tell me|mujhe|give me|"
                   r"zara|please|theek hai|thik hai|thik h|haan|haan ji|meri|mere|mera|my|main|mai|ab|मुझे|बताओ|बताइए|जी|सर|तो|अच्छा|ज़रा|जरा|ठीक है|हाँ|हां|"
                   r"मेरी|मेरे|मेरा|मैं|अब)(?![a-z])\s*[,]?\s*)+")  # whole words: "okay" is not "ok" + "ay", "mainly" not "main" + "ly"
_TAIL = re.compile(r"(?:\s*(?:batao|bataiye|bata do|bolo|please|na|zara|sir|ji|ab|जरा|ज़रा|बताओ|बताइए|बोलो|सर|जी|अब))+$")

_DATE = [
    re.compile(r"^(?:aaj|today|आज)?\s*(?:ki|ka|की|का)?\s*(?:kya|what|konsi|kaun ?si|kon ?si|क्या|कौन ?सी)?\s*(?:tarikh|tareekh|tarik|date|तारीख़|तारीख|डेट)"
               r"\s*(?:kya|what|konsi|kaun ?si|क्या|कौन ?सी)?\s*(?:hai|h|है|is it|today|aaj|आज)?$"),
    re.compile(r"^what(?:s| is) (?:the |todays )?date(?: today)?$"),
    re.compile(r"^(?:aaj|आज)\s*(?:kya|konsi|kaun ?si|क्या|कौन ?सी)\s*(?:tarikh|tareekh|date|तारीख़|तारीख|डेट)\s*(?:hai|h|है)?$"),
]
_DAY = [
    re.compile(r"^(?:aaj|today|आज)\s*(?:kya|kaun ?sa|konsa|kon ?sa|which|क्या|कौन ?सा|कौनसा)\s*(?:din|day|दिन|vaar|war|वार)\s*(?:hai|h|is it|है)?$"),
    re.compile(r"^what day is (?:it|today)$|^which day is (?:it|today)$|^today is which day$"),
    re.compile(r"^(?:aaj|आज)\s*(?:kaun ?sa|konsa|kon ?sa|कौन ?सा|कौनसा)\s*(?:vaar|war|वार)\s*(?:hai|h|है)?$"),
]
_TIME = [
    re.compile(r"^(?:abhi|ab|right now|अभी|अब)?\s*(?:time|samay|टाइम|समय)\s*(?:kya|kitna|what|क्या|कितना)?\s*(?:hua|ho gaya|is it|हुआ|हो गया)?\s*(?:hai|h|है)?$"),
    re.compile(r"^(?:abhi|ab|अभी|अब)?\s*(?:kitne|kitna|कितने|कितना)\s*(?:baje|बजे)\s*(?:hain|hai|h|हैं|है)?$"),
    re.compile(r"^what(?:s| is) the time(?: now)?$|^what time is it(?: now)?$"),
]

# ---- the shapes the lookups answer (1 Dec 2026) --------------------------------------------------------------------------
_NAME = r"(?P<name>[a-zऀ-ॿ][a-zऀ-ॿ.-]*(?:\s+[a-zऀ-ॿ][a-zऀ-ॿ.-]*){0,2})"
_HAI = r"(?:\s+(?:hai|hain|h|है|हैं))?"
_NUMBER = [
    re.compile(rf"^{_NAME}\s+(?:ka|ki|ke|का|की|के)\s+(?:number|no|num|phone|mobile|contact|नंबर|नम्बर|फ़ोन|फोन|मोबाइल)(?:\s*(?:number|नंबर))?"
               rf"(?:\s+(?:kya|क्या))?{_HAI}$"),
    re.compile(rf"^(?:whats|what is|whats the|what is the)?\s*{_NAME}s?\s+(?:number|phone|contact|mobile)(?:\s+number)?$"),
    re.compile(rf"^(?:number|phone|contact|mobile|नंबर)\s+(?:of|for)\s+{_NAME}$"),
    re.compile(rf"^{_NAME}\s+(?:ka|का)\s+(?:number|नंबर)\s+(?:do|dedo|de do|chahiye|दो|दे दो|चाहिए)$"),
]
# "uska number", "office ka number": the thread or the brain decides who; never a lookup by these words.
_NOT_A_NAME = {"uska", "uski", "iska", "iski", "unka", "unki", "inka", "us", "is", "un", "in", "mera", "mere", "meri", "apna", "apne", "wo", "woh",
               "ye", "yeh", "this", "that", "his", "her", "their", "my", "the", "उसका", "उसकी", "इसका", "इसकी", "उनका", "मेरा", "मेरी", "अपना",
               "office", "company", "staff", "team", "md", "sir", "boss", "jarvis", "ऑफिस", "कंपनी", "स्टाफ"}
_STAFF = [
    re.compile(r"^(?:mere|meri|my|मेरे|मेरी)?\s*(?:staff|team|स्टाफ|स्टाफ़|टीम)\s*(?:mein|me|में|par|pe)?\s*(?:kitne|kitni|kitna|कितने|कितनी|कितना)\s*"
               r"(?:log|logo|logon|jane|bande|members?|people|लोग|जने|बंदे)?\s*(?:hain|hai|h|हैं|है)?$"),
    re.compile(r"^(?:kitne|kitna|कितने|कितना)\s*(?:log|लोग)?\s*(?:mere|meri|मेरे|मेरी)?\s*(?:staff|team|स्टाफ|स्टाफ़|टीम)\s*(?:mein|में)?\s*(?:hain|hai|h|है|हैं)?$"),
    re.compile(r"^how many (?:people|members|staff|employees)(?: are)?(?: there)?(?: in| on| do i have in)?\s*(?:my|the)?\s*(?:staff|team)?$"),
    re.compile(r"^(?:staff|team) (?:count|strength|size)$"),
]
_WHAT = r"(?P<what>meetings?|मीटिंग्स|मीटिंग|tasks?|kaam|काम|टास्क्स|टास्क|calls?|कॉल्स|कॉल)"
_DAYWORD = (r"(?P<day>aaj|kal|today|tomorrow|आज|कल|parso|parson|परसों|(?:(?:is|agle|agla|next|this|aane wale|coming)\s+)?"
            r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|somvar|mangalvar|budhvar|guruvar|shukravar|shanivar|ravivar|"
            r"सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार))")
# The small words between the day and the thing, any number of them in any order (9 Dec 2026: "theek hai, kal ki meri
# meeting batao" fell to the model because "ki meri" was two of them and the shape allowed one).
_SMALL = r"(?:(?:ki|ke|ka|की|के|का|meri|mere|mera|मेरी|मेरे|मेरा|saari|sari|sab|sabhi|सारी|सब|सभी|all|my|the|wali|wale|वाली|वाले|toh|to|तो)\s*)*"
_COUNT = [
    re.compile(rf"^{_DAYWORD}\s*{_SMALL}(?:kitni|kitne|कितनी|कितने)\s*{_WHAT}{_HAI}$"),
    re.compile(rf"^{_DAYWORD}\s*{_SMALL}{_WHAT}\s*(?:kitni|kitne|कितनी|कितने){_HAI}$"),
    re.compile(rf"^how many {_WHAT}\s*(?:do i have|are there|have i got|i have)?\s*{_DAYWORD}$"),
]
_NEXT = [
    re.compile(r"^(?:meri|मेरी|my)?\s*(?:agli|agla|next|अगली|अगला|नेक्स्ट)\s*(?P<what>meeting|call|मीटिंग|कॉल)?\s*(?:kab|kya|kaunsi|kaun si|konsi|कब|क्या|कौन ?सी)?"
               r"\s*(?:hai|h|है)?$"),
    re.compile(r"^(?:whats|what is|when is|whens)?\s*(?:my|the)?\s*next\s*(?P<what>meeting|call)?(?:\s*(?:up|today))?$"),
]
_FREE_NOW = [
    re.compile(r"^(?:kya|क्या)?\s*(?:main|mai|mein|मैं)?\s*(?:abhi|ab|अभी|अब)\s*(?:main|मैं)?\s*(?:free|khali|फ्री|खाली)\s*(?:hoon|hun|hu|hain|hai|हूँ|हूं|हैं|है)?\s*(?:kya|क्या)?$"),
    re.compile(r"^(?:kya|क्या)?\s*(?:main|मैं)\s*(?:free|फ्री)\s*(?:hoon|hun|हूँ|हूं)\s*(?:kya|क्या)?\s*(?:abhi|अभी)$"),
    re.compile(r"^am i free(?: right)?(?: now)?$"),
    re.compile(r"^(?:free|khali|फ्री|खाली)\s*(?:hoon|hun|hu|हूँ|हूं)\s*(?:kya|क्या)?\s*(?:abhi|अभी)?$"),  # "main free hoon kya abhi" (the lead strips "main")
]
_FREE_DAY = [
    re.compile(rf"^{_DAYWORD}\s*(?:main|mai|मैं)?\s*(?:kab|कब)\s*(?:kab)?\s*(?:free|khali|फ्री|खाली)\s*(?:hoon|hun|hu|हूँ|हूं)?$"),
    re.compile(rf"^{_DAYWORD}\s*(?:main|mai|मैं)?\s*(?:free|khali|फ्री|खाली)\s*(?:hoon|hun|hu|हूँ|हूं)\s*(?:kya|क्या)?$"),  # "kal main free hoon?"
    re.compile(rf"^{_DAYWORD}\s*(?:ka|mera|का|मेरा)?\s*(?:free|फ्री)\s*(?:time|टाइम)\s*(?:kya|kab|kitna|क्या|कब|कितना)?\s*(?:hai|है)?$"),
    re.compile(rf"^when am i free {_DAYWORD}$"),
]

# ---- the lanes of 3 Dec 2026: a day's list, a person's work, the latest updates ---------------------------------------
# His rule: what Django can read and say itself never goes to the model. "aaj ki meeting batao", "Mansi ke task kya
# hain", "koi update hai": the day, the person or the pile, read from the same lookups and said in one line.
_THING = (r"(?P<what>meetings?|मीटिंग्स|मीटिंग|calls?|कॉल्स|कॉल|tasks?|kaam|काम|टास्क्स|टास्क|schedule|plan|program|शेड्यूल|प्लान|कार्यक्रम|"
          r"kya kya|क्या क्या|kya|क्या)")
_DAYLIST = [
    re.compile(rf"^{_DAYWORD}\s*{_SMALL}{_THING}\s*(?:list|लिस्ट)?"
               r"\s*(?:kya|kaun ?si|konsi|kaunsi|kaun ?se|konse|kya kya|क्या|कौन ?सी|कौन ?से|क्या क्या|hai kya|है क्या)?\s*(?:hai|hain|h|है|हैं)?$"),
    re.compile(rf"^(?:what(?:s| is| are)?|whats)\s*(?:my|the)?\s*(?:all)?\s*{_THING}\s*(?:for|on)?\s*{_DAYWORD}$"),
    re.compile(rf"^(?:my|the)?\s*{_THING}\s*(?:for|on)?\s*{_DAYWORD}$"),
]
_PERSON_ITEMS = [
    re.compile(rf"^{_NAME}\s+(?:ke|ka|ki|के|का|की)\s+(?:kitne|kitna|कितने|कितना)?\s*(?:tasks?|kaam|work|pending|टास्क|टास्क्स|काम|पेंडिंग)"
               r"\s*(?:pending|baaki|baki|bache|बाकी|पेंडिंग|बचे)?\s*(?:kya|kaun ?se|konse|kitne|kitna|क्या|कौन ?से|कितने|कितना)?\s*(?:hai|hain|h|है|हैं)?$"),
    re.compile(rf"^(?:what(?:s| is| are)?)?\s*{_NAME}s?\s+(?:pending|open)?\s*(?:tasks?|work)(?:\s+(?:pending|list|status))?$"),
    re.compile(rf"^(?:what(?:s| is)?)?\s*(?:pending|open)\s+(?:with|for|on)\s+{_NAME}$"),
]
_LATEST = [
    re.compile(r"^(?:koi|kya|kuch|कोई|क्या|कुछ)?\s*(?:naya|nayi|naye|नया|नई|नए|latest|new|fresh)?\s*(?:update|updates|अपडेट|अपडेट्स|news)"
               r"\s*(?:hai|hain|h|है|हैं|aaya|aaye|आया|आए|kya hai|क्या है|kya hain|क्या हैं)?\s*(?:kya|क्या)?$"),
    re.compile(r"^(?:what(?:s| is| are)?|any|whats)\s*(?:the)?\s*(?:new|latest)?\s*(?:update|updates|news)(?:\s+(?:today|for me|there|now))?$"),
    re.compile(r"^(?:kya|क्या|kuch|कुछ|koi|कोई)\s*(?:naya|नया)?\s*(?:aaya|aya|आया)\s*(?:hai|है)?$"),
    re.compile(r"^(?:naya|नया)\s*(?:kya|क्या)\s*(?:hai|है)$"),
    re.compile(r"^(?:latest|new)\s*(?:update|updates)?$"),
]
_DAY_WORDS = {"aaj", "kal", "today", "tomorrow", "आज", "कल", "parso", "परसों"}
LIST_SHOWN = 5

_HI_MONTHS = ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
_HI_DAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]


def _plain(said: str) -> str:
    s = re.sub(r"['’]", "", hinglish.normalise(said).lower())   # "what's" stays one word; "btao", "kl", "h" read as the words they are
    s = re.sub(r"(?<=\S)-(?=\S)", " ", s)    # "क्या-क्या", "kya-kya": the recogniser's hyphen is a space (9 Dec 2026)
    s = re.sub(r"[?!.,।\"]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _LEAD.sub("", s).strip()
    s = _TAIL.sub("", s).strip()
    return s


def kind_of(said: str) -> str:
    """'date', 'day', 'time', or '' when the sentence is anything more than that question."""
    s = _plain(said)
    if not s or len(s.split()) > 6:
        return ""
    for kind, shapes in (("date", _DATE), ("day", _DAY), ("time", _TIME)):
        if any(p.match(s) for p in shapes):
            return kind
    return ""


def lines_for(kind: str, now=None) -> tuple[str, str]:
    """(English, Hindi) for the clock question."""
    now = now or tu.now_local()
    d = now.date()
    if kind == "date":
        return (f"Today is {d:%A}, {d.day} {d:%B} {d.year}.", f"आज {d.day} {_HI_MONTHS[d.month - 1]} {d.year}, {_HI_DAYS[d.weekday()]} है।")
    if kind == "day":
        return (f"Today is {d:%A}.", f"आज {_HI_DAYS[d.weekday()]} है।")
    hour = now.hour % 12 or 12
    en = f"It is {hour}:{now.minute:02d} {'am' if now.hour < 12 else 'pm'}."
    said = tu.fmt_time_hi(now)
    return (en, f"अभी {said} हुए हैं।" if said.endswith("मिनट") else f"अभी {said} हैं।")  # "अभी 3 बजकर 12 मिनट हुए हैं।"


def _match(shapes, s: str):
    for p in shapes:
        m = p.match(s)
        if m:
            return m
    return None


def shape_of(said: str) -> str:
    """Which lookup shape the sentence is ('number', 'staff', 'count', 'next', 'free_now', 'free_day', 'day_list',
    'person_items', 'latest'), or ''."""
    s = _plain(said)
    if not s or len(s.split()) > 9:
        return ""
    m = _match(_NUMBER, s)
    if m and _name_of(m):
        return "number"
    for name, shapes in (("staff", _STAFF), ("count", _COUNT), ("next", _NEXT), ("free_now", _FREE_NOW), ("free_day", _FREE_DAY),
                         ("latest", _LATEST), ("day_list", _DAYLIST)):
        if _match(shapes, s):
            return name
    m = _match(_PERSON_ITEMS, s)
    if m and _name_of(m):
        return "person_items"
    return ""


_HONORIFIC = re.compile(r"\s+(?:sir|madam|sahab|saheb|sahib|सर|मैडम|साहब)$")


def _name_of(m) -> str:
    name = _HONORIFIC.sub("", " ".join(m.group("name").split()))  # "Ankur sir ka number" (10 Dec 2026): the person is Ankur
    words = [w for w in re.findall(r"[a-zऀ-ॿ]+", name)]
    if not words or any(w in _NOT_A_NAME or w in _DAY_WORDS for w in words) or not services.norm_person(name):
        return ""
    return name


# ---- the answers ---------------------------------------------------------------------------------------------------------
def _day_for(word: str, today):
    """The date a day word names: today, tomorrow, the day after, or the coming weekday (8 Dec 2026: parso and the
    weekdays, by the server's own rules in core/dayresolve.py; ahead, since the lists are of what is to come)."""
    low = " ".join((word or "").lower().split())
    if low in ("kal", "tomorrow", "कल"):
        return today + timedelta(days=1)
    if low in ("parso", "parson", "परसों"):
        return today + timedelta(days=2)
    if low in ("aaj", "today", "आज", ""):
        return today
    from . import dayresolve  # noqa: PLC0415 — dayresolve builds on this module's neighbours
    found = dayresolve.resolve_day(low, tu.now_local(), is_write=True)  # ahead, the way "Friday" is meant in a plan
    return found[0].date if found else today


def _day_words(day, today) -> tuple[str, str]:
    """(English, Hindi) for a day: today / tomorrow / the weekday."""
    if day == today:
        return "today", "आज"
    if day == today + timedelta(days=1):
        return "tomorrow", "कल"
    return day.strftime("%A"), _HI_DAYS[day.weekday()]


def _at(day, hhmm: str):
    h, m = hhmm.split(":")
    return tu.combine_local(day, time(int(h), int(m)))


def _number(user, name: str) -> tuple[str, str] | None:
    from . import whatsapp  # noqa: PLC0415 — whatsapp builds on services

    try:
        number, who = whatsapp.number_for(user, name, partners=False)  # the team, the staff directory, his contacts: no network call here
    except services.ServiceError:
        return None  # two people fit the name: the brain asks which
    if not who:
        return None  # a stranger (or a number said outright): the brain says so and offers to save them
    who = re.sub(r"\s*\((?:contact|staff panel|partner)\)\s*$", "", who).strip()
    if not number:
        return (f"{who}'s number is not saved.", f"{who} का नंबर सेव नहीं है।")
    shown = whatsapp.shown(number)
    return (f"{who}'s number is {shown}.", f"{who} का नंबर {shown} है।")


def _department(group: str) -> str | None:
    """The department named, "" for everyone, None for a word that names no department (the brain reads it then)."""
    if not (group or "").strip():
        return ""
    from . import listviews  # noqa: PLC0415 — listviews builds on datacards, which builds on ask
    return listviews.department_named(group) or None


def _staff_count(f, group: str = "") -> tuple[str, str] | None:
    dept = _department(group)
    if dept is None:
        return None
    n = ask._staff(f, {"department": dept})["count"]  # noqa: SLF001 — the brain's own lookup
    if dept:
        return (f"There are {n} people in {dept}.", f"{dept} में {n} लोग हैं।")
    return (f"There are {n} people on the staff.", f"स्टाफ में {n} लोग हैं।")


STAFF_NAMED = 3  # the people with the most open work, named after the totals


def _staff_work(f, group: str = "") -> tuple[str, str] | None:
    """"staff ke kitne kaam pending hain", "accounts walon ka kitna kaam baaki hai" (11 Dec 2026: this was answered with
    HIS own pending list): the whole staff's (or one department's) open and late work, the staff card's own numbers,
    the few with the most named. None for a department the directory does not know (the brain reads it then)."""
    dept = _department(group)
    if dept is None:
        return None
    people = ask._staff(f, {"department": dept}).get("people") or []  # noqa: SLF001 — the same rows as the staff card
    where_en, where_hi = (f"in {dept}", f"{dept} में") if dept else ("with the staff", "स्टाफ के पास")
    total = sum(int(p.get("open_tasks") or 0) for p in people)
    late = sum(int(p.get("late") or 0) for p in people)
    busy = sorted((p for p in people if int(p.get("open_tasks") or 0)), key=lambda p: (-int(p["open_tasks"]), -int(p.get("late") or 0)))
    if not total:
        return (f"Nothing is pending {where_en}.", f"{where_hi} कोई काम pending नहीं है।")
    named = busy[:STAFF_NAMED]
    def _one(p: dict, hindi: bool) -> str:
        n, l = int(p["open_tasks"]), int(p.get("late") or 0)
        return f"{p['name']} {n}" + (f" ({l} {'लेट' if hindi else 'late'})" if l else "")
    en = (f"{total} task{'s' if total != 1 else ''} pending {where_en}, among {len(busy)} {'people' if len(busy) != 1 else 'person'}"
          + (f"; {late} late." if late else ".") + " Most: " + ", ".join(_one(p, False) for p in named) + ".")
    hi = (f"{where_hi} {total} काम pending {'हैं' if total != 1 else 'है'}, {len(busy)} {'लोगों' if len(busy) != 1 else 'व्यक्ति'} के पास"
          + (f"; {late} लेट {'हैं' if late != 1 else 'है'}।" if late else "।") + " सबसे ज़्यादा: " + ", ".join(_one(p, True) for p in named) + "।")
    return en, hi


def _count(f, day_word: str, what: str) -> tuple[str, str]:
    day = _day_for(day_word, f.today)
    items = ask._diary(f, {"day": day.isoformat()})["days"][0]["items"]  # noqa: SLF001
    en_day, hi_day = _day_words(day, f.today)
    meetings = sum(1 for b in items if b["kind"] == "MEETING" and not b.get("overdue"))
    calls = sum(1 for b in items if b["kind"] == "CALL" and not b.get("overdue"))
    tasks = sum(1 for b in items if b["kind"] not in ("MEETING", "CALL") and not b.get("overdue"))
    if what.startswith(("meeting", "मीटिंग")):
        if not meetings and not calls:
            return (f"No meetings {en_day}.", f"{hi_day} कोई मीटिंग नहीं है।")
        en = f"{meetings} meeting{'s' if meetings != 1 else ''} {en_day}." if meetings else f"No meetings {en_day}."
        hi = f"{hi_day} {meetings} मीटिंग {'हैं' if meetings != 1 else 'है'}।" if meetings else f"{hi_day} कोई मीटिंग नहीं है।"
        if calls:
            en += f" And {calls} call{'s' if calls != 1 else ''}."
            hi += f" और {calls} कॉल।"
        return en, hi
    if what.startswith(("call", "कॉल")):
        if not calls:
            return (f"No calls {en_day}.", f"{hi_day} कोई कॉल नहीं है।")
        return (f"{calls} call{'s' if calls != 1 else ''} {en_day}.", f"{hi_day} {calls} कॉल {'हैं' if calls != 1 else 'है'}।")
    if not tasks:
        return (f"No tasks {en_day}.", f"{hi_day} कोई काम नहीं है।")
    return (f"{tasks} task{'s' if tasks != 1 else ''} {en_day}.", f"{hi_day} {tasks} काम {'हैं' if tasks != 1 else 'है'}।")


def _next(f, what: str) -> tuple[str, str, dict | None]:
    kinds = ["MEETING", "CALL"] if what else []
    found = ask._next_up(f, {"count": 1, "kinds": kinds})["items"]  # noqa: SLF001
    if not found:
        return ("No meeting ahead." if what else "Nothing ahead.", "आगे कोई मीटिंग नहीं है।" if what else "आगे कुछ नहीं है।", None)
    b = found[0]
    start = _local(b["start"])
    en_day, hi_day = _day_words(start.date(), f.today)
    focus = {"id": str(b["id"]), "scope": "private" if b.get("personal") else "shared", "title": b["title"]}
    return (f"{b['title']}, {en_day} at {tu.fmt_time(start)}.", f"{b['title']}, {hi_day} {tu.fmt_time_hi(start)}।", focus)


def _local(stamp: str):
    from datetime import datetime  # noqa: PLC0415

    return datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=tu.IST)


def _free_now(f) -> tuple[str, str] | None:
    prefs = services.get_prefs(f.user)
    if scheduling.is_off_day(prefs, f.today):
        return ("Yes, it's a day off.", "हाँ, आज छुट्टी है।")
    start, end = scheduling.office_hours(prefs, f.today)
    if not start <= f.now < end:
        return None  # outside office hours the brain answers, with the day in front of it
    windows = ask._diary(f, {"day": "today"})["days"][0]["free"]  # noqa: SLF001
    now = f.now.strftime("%H:%M")
    for w in windows:
        if w["from"] <= now < w["to"]:
            till = _at(f.today, w["to"])
            return (f"Yes, free until {tu.fmt_time(till)}.", f"हाँ, {tu.fmt_time_hi(till)} तक फ्री हैं।")
    ahead = [w for w in windows if w["from"] > now]
    if ahead:
        a, b = _at(f.today, ahead[0]["from"]), _at(f.today, ahead[0]["to"])
        return (f"No. Free from {tu.fmt_time(a)} to {tu.fmt_time(b)}.", f"नहीं, {tu.fmt_time_hi(a)} से {tu.fmt_time_hi(b)} तक फ्री हैं।")
    return ("No, no free time left today.", "नहीं, आज और फ्री टाइम नहीं है।")


def _free_day(f, day_word: str) -> tuple[str, str]:
    day = _day_for(day_word, f.today)
    facts = ask._diary(f, {"day": day.isoformat()})["days"][0]  # noqa: SLF001
    en_day, hi_day = _day_words(day, f.today)
    if facts.get("off_day"):
        return (f"{en_day.capitalize()} is a day off.", f"{hi_day} छुट्टी है।")
    windows = facts["free"][:3]
    if not windows:
        return (f"No free time {en_day}.", f"{hi_day} कोई फ्री टाइम नहीं है।")
    en = ", then ".join(f"{tu.fmt_time(_at(day, w['from']))} to {tu.fmt_time(_at(day, w['to']))}" for w in windows)
    hi = ", फिर ".join(f"{tu.fmt_time_hi(_at(day, w['from']))} से {tu.fmt_time_hi(_at(day, w['to']))}" for w in windows)
    more = len(facts["free"]) - len(windows)
    return (f"Free {en_day}: {en}" + (f", and {more} more." if more > 0 else "."), f"{hi_day} {hi} तक फ्री हैं" + (f", और {more} बार।" if more > 0 else "।"))


def _time_of(b: dict, hindi: bool) -> str:
    if not b.get("start"):
        return ""
    at = _local(b["start"])
    return tu.fmt_time_hi(at) if hindi else tu.fmt_time(at)


def _day_list(f, day_word: str, what: str) -> tuple[str, str]:
    """"aaj ki meetings batao", "kal kya hai": the day's items of that kind (or all of them), timed ones with their
    time, at most LIST_SHOWN and a count of the rest; the late items only as a count."""
    day = _day_for(day_word, f.today)
    facts = ask._diary(f, {"day": day.isoformat()})["days"][0]  # noqa: SLF001
    en_day, hi_day = _day_words(day, f.today)
    what = what.lower()
    if what.startswith(("meeting", "मीटिंग")):
        kinds, noun_en, noun_hi = {"MEETING"}, "meeting", "मीटिंग"
    elif what.startswith(("call", "कॉल")):
        kinds, noun_en, noun_hi = {"CALL"}, "call", "कॉल"
    elif what.startswith(("task", "kaam", "काम", "टास्क")):
        kinds, noun_en, noun_hi = None, "task", "काम"
    else:
        kinds, noun_en, noun_hi = set(), "", ""  # everything
    items = [b for b in facts["items"] if not b.get("overdue")]
    late = sum(1 for b in facts["items"] if b.get("overdue"))
    if kinds:
        items = [b for b in items if b["kind"] in kinds]
    elif kinds is None:
        items = [b for b in items if b["kind"] not in ("MEETING", "CALL")]
    if facts.get("off_day") and not items:
        en, hi = f"{en_day.capitalize()} is a day off.", f"{hi_day} छुट्टी है।"
        if late:  # 13 Dec 2026: on his day off "mere kitne task hain" got only "आज छुट्टी है।"; the old pending still count
            en += f" {late} older item{'s are' if late != 1 else ' is'} still pending."
            hi += f" पहले के {late} अभी भी pending हैं।"
        return en, hi
    if not items:
        en = f"No {noun_en}s {en_day}." if noun_en else f"Nothing {en_day}."
        hi = f"{hi_day} कोई {noun_hi} नहीं है।" if noun_hi else f"{hi_day} कुछ नहीं है।"
        if late:
            en += f" {late} older item{'s are' if late != 1 else ' is'} still pending."
            hi += f" पहले के {late} अभी भी pending हैं।"
        return en, hi
    n = len(items)
    shown = items[:LIST_SHOWN]
    parts_en = [" ".join(x for x in (_time_of(b, False), b["title"]) if x) for b in shown]
    parts_hi = [" ".join(x for x in (_time_of(b, True), b["title"]) if x) for b in shown]
    if noun_en:
        head_en = f"{n} {noun_en}{'s' if n != 1 else ''} {en_day}: "
        head_hi = f"{hi_day} {n} {noun_hi} {'हैं' if n != 1 else 'है'}: "
    else:
        meetings = sum(1 for b in items if b["kind"] == "MEETING")
        calls = sum(1 for b in items if b["kind"] == "CALL")
        tasks = n - meetings - calls
        groups_en = [g for g in (f"{meetings} meeting{'s' if meetings != 1 else ''}" if meetings else "", f"{calls} call{'s' if calls != 1 else ''}" if calls else "",
                                 f"{tasks} task{'s' if tasks != 1 else ''}" if tasks else "") if g]
        groups_hi = [g for g in (f"{meetings} मीटिंग" if meetings else "", f"{calls} कॉल" if calls else "", f"{tasks} काम" if tasks else "") if g]
        head_en = f"{en_day.capitalize()}: {', '.join(groups_en)}: "
        head_hi = f"{hi_day} {' और '.join([', '.join(groups_hi[:-1]), groups_hi[-1]] if len(groups_hi) > 1 else groups_hi)} {'हैं' if n != 1 else 'है'}: "
    more = n - len(shown)
    tail_en = (f", and {more} more." if more else ".") + (f" {late} older item{'s are' if late != 1 else ' is'} still pending." if late else "")
    tail_hi = (f", और {more}।" if more else "।") + (f" पहले के {late} अभी भी pending हैं।" if late else "")
    return head_en + ", ".join(parts_en) + tail_en, head_hi + ", ".join(parts_hi) + tail_hi


def _person_items(f, name: str) -> tuple[str, str] | None:
    """"Mansi ke task kya hain": the open work of one person on the team or the staff, as the brain's person lookup
    gives it; None when the name is not one person (the brain reads it then, with the thread in front of it)."""
    facts = ask._person(f, {"name": name})  # noqa: SLF001
    found = facts.get("found") or []
    team = [e for e in found if "open_work" in e]       # a team member (a JARVIS account)
    staff = [e for e in found if "open_work" not in e]  # the company panel's directory
    if len(team) == 1:
        e = team[0]  # the team member first: the staff directory often holds the same first name
    elif not team and len(staff) == 1:
        e = staff[0]
    else:
        return None  # nobody, or two people the brain must ask about
    who = e.get("name") or name
    if "open_work" in e:
        n, late, briefs = int(e.get("open_work") or 0), int(e.get("late_work") or 0), e.get("work") or []
    else:
        panel = e.get("panel_tasks")
        briefs = panel if isinstance(panel, list) and panel else (e.get("given_through_jarvis") or [])
        n = len(panel) if isinstance(panel, list) and panel else int(e.get("given_by_speaker_through_jarvis_open") or 0)
        late = sum(1 for b in briefs if isinstance(b, dict) and b.get("overdue"))
    if not n:
        return (f"Nothing is pending with {who}.", f"{who} का कोई काम pending नहीं है।")
    titles = [str(b.get("title") or "") for b in briefs if isinstance(b, dict) and b.get("title")][:LIST_SHOWN]
    more = n - len(titles)
    en = f"{n} task{'s' if n != 1 else ''} pending with {who}: " + ", ".join(titles) + (f", and {more} more." if more > 0 else ".")
    hi = f"{who} के {n} काम pending हैं: " + ", ".join(titles) + (f", और {more}।" if more > 0 else "।")
    if late:
        en += f" {late} {'are' if late != 1 else 'is'} late."
        hi += f" {late} देर से {'हैं' if late != 1 else 'है'}।"
    return en, hi


def _latest(f) -> tuple[str, str]:
    """"koi update hai": the pile of what came, counted, the newest few named."""
    w = ask._waiting(f, {})  # noqa: SLF001
    count = int(w.get("count") or 0)
    if not count:
        return ("No new updates.", "कोई नया अपडेट नहीं है।")
    names = []
    for it in (w.get("items") or [])[:3]:
        who = str(it.get("from") or "").strip()
        title = str(it.get("title") or "").strip()
        names.append(f"{who}: {title}" if who and title else title or who)
    more = count - len(names)
    en = f"{count} update{'s' if count != 1 else ''}: " + ", ".join(names) + (f", and {more} more." if more > 0 else ".")
    hi = f"{count} अपडेट {'हैं' if count != 1 else 'है'}: " + ", ".join(names) + (f", और {more}।" if more > 0 else "।")
    return en, hi


def _day_tip(f, day_word: str):
    """After a day's list: free time and what fits in it, and today the one thing that needs him (core/suggest.py)."""
    from . import suggest  # noqa: PLC0415

    try:
        day = _day_for(day_word, f.today)
        facts = ask._diary(f, {"day": day.isoformat()})["days"][0]  # noqa: SLF001 — f.dash is already read: no second fetch
        return suggest.for_day(f, day, facts, offers=True)  # ending in one question a yes carries out (12 Dec 2026)
    except Exception:  # noqa: BLE001 — the list stands without the suggestion
        log.exception("day suggestion failed")
        return None


def offer_tip(f, day_word: str = "", answer: str = "", person: str = "", staff_only: bool = False):
    """After another work answer (free time, pending, the next meeting, a count, someone's work): one offer a yes
    carries out (core/suggest.py offer_tip), or None. `answer`: the answer's own words (a window it already said is not
    said again)."""
    from . import suggest  # noqa: PLC0415

    try:
        day = _day_for(day_word, f.today)
        if day < f.today:
            return None
        facts = ask._diary(f, {"day": day.isoformat()})["days"][0]  # noqa: SLF001
        return suggest.offer_tip(f, day, facts, short_if=answer, person=person, staff_only=staff_only)
    except Exception:  # noqa: BLE001 — the answer stands without the offer
        log.exception("offer after an answer failed")
        return None


def lookup(user, said: str, include_private: bool = True) -> tuple[str, str, dict | None, object] | None:
    """(English line, Hindi line, the item to focus on or None, a suggestion to add or None) for a sentence one of the
    shapes answers; None otherwise."""
    s = _plain(said)
    if not s or len(s.split()) > 9:
        return None
    m = _match(_NUMBER, s)
    if m:
        name = _name_of(m)
        if not name:
            return None
        lines = _number(user, name)
        return (*lines, None, None) if lines else None
    if _match(_LATEST, s):
        return (*_latest(ask._Facts(user, include_private)), None, None)  # noqa: SLF001
    m = _match(_DAYLIST, s)
    if m:
        f = ask._Facts(user, include_private)  # noqa: SLF001
        return (*_day_list(f, m.group("day"), m.group("what") or ""), None, _day_tip(f, m.group("day")))
    m = _match(_PERSON_ITEMS, s)
    if m:
        name = _name_of(m)
        if not name:
            return None
        f = ask._Facts(user, include_private)  # noqa: SLF001
        lines = _person_items(f, name)
        return (*lines, None, offer_tip(f, person=name)) if lines else None
    if _match(_STAFF, s):
        return (*_staff_count(ask._Facts(user, include_private)), None, None)  # noqa: SLF001
    m = _match(_COUNT, s)
    if m:
        f = ask._Facts(user, include_private)  # noqa: SLF001
        return (*_count(f, m.group("day"), m.group("what")), None, offer_tip(f, m.group("day")))
    m = _match(_NEXT, s)
    if m:
        f = ask._Facts(user, include_private)  # noqa: SLF001
        en, hi, focus = _next(f, m.group("what") or "")
        return en, hi, focus, offer_tip(f, answer=f"{en} {hi}")
    if _match(_FREE_NOW, s):
        f = ask._Facts(user, include_private)  # noqa: SLF001
        lines = _free_now(f)
        return (*lines, None, offer_tip(f, answer=" ".join(lines))) if lines else None
    m = _match(_FREE_DAY, s)
    if m:
        f = ask._Facts(user, include_private)  # noqa: SLF001
        lines = _free_day(f, m.group("day"))
        return (*lines, None, offer_tip(f, m.group("day"), answer=" ".join(lines)))
    return None


def _clash_offer_for(user, said: str, include_private: bool) -> tuple[str, str] | None:
    """For a day's list or count of meetings: the clash on that day, said and offered (core/lanes.py clash_offer)."""
    s = _plain(said)
    m = _match(_DAYLIST, s) or _match(_COUNT, s)
    if not m:
        return None
    return clash_offer_on(user, said, include_private, m.group("day"), m.group("what") or "")


def clash_offer_on(user, said: str, include_private: bool, day_word: str, what: str) -> tuple[str, str] | None:
    """The clash offer for a day read by the reader (its day word and what was asked about); none for tasks."""
    if (what or "").lower().startswith(("task", "kaam", "काम", "टास्क")):
        return None
    try:
        from . import lanes  # noqa: PLC0415 — lanes builds on this module
        return lanes.clash_offer(user, said, include_private, _day_for(day_word, tu.today_local()))
    except Exception:  # noqa: BLE001 — the list stands without the offer
        log.exception("clash offer failed")
        return None


def _draft(user, said: str, en: str, hi: str) -> dict:
    lang = organise.language_of(user, said)
    speak_hi = lang == "hi"
    return {
        "action": "answer", "intent": "quick", "engine": "quick", "model": "", "transcript": said,
        "title": "", "kind": "TASK", "priority": "NORMAL", "due_date": "", "due_time": "", "due_label": "",
        "spoken_reply": en, "reply_en": en, "reply_hi": hi, "speak_text": hi if speak_hi else en, "speak_lang": "hi" if speak_hi else "en",
        "reply_language": lang, "needs_clarification": False, "question": "", "question_hi": "", "warnings": [],
        "booked": False, "saved_now": False, "undo": False, "card_done": True,
        "view": None, "targets": [], "target": None, "batch": [], "silent": False,
    }


def answer(user, said: str, include_private: bool = True) -> dict | None:
    """The draft the phone and the voice line already act on, or None when the sentence is for the brain."""
    kind = kind_of(said)
    if kind:
        en, hi = lines_for(kind)
        return _draft(user, said, en, hi)
    try:
        found = lookup(user, said, include_private)
    except Exception:  # noqa: BLE001 — a lookup that fails here only means the brain answers, as before
        log.exception("quick lookup failed")
        return None
    if not found:
        return None
    en, hi, focus, tip = found
    # A day's meetings read out with two at once: said, and a move of one offered (10 Dec 2026: "dono 10 baje hain" was
    # left at that). The offer opens the clash question, so his "haan" next moves it (core/lanes.py _clash_answer).
    return say(user, said, en, hi, focus=focus, tip=tip, offer=_clash_offer_for(user, said, include_private), shape=shape_of(said))


def say(user, said: str, en: str, hi: str, focus: dict | None = None, tip=None, offer: tuple[str, str] | None = None,
        shape: str = "") -> dict:
    """The draft for lines code worked out (a lookup by pattern, or a reading by the reader, core/reader.py), with the
    bookkeeping every answer gets: the thread, the focus, the suggestion kept."""
    if offer:
        en, hi = en + offer[0], hi + offer[1]
    elif tip:
        # No clash to ask about: free time and what fits in it, and the one thing that needs him (11 Dec 2026, his ask),
        # ending in the offer a yes carries out (12 Dec 2026). A clash question is never followed by more words, so his
        # "haan" next still answers it.
        en, hi = f"{en} {tip.en}", f"{hi} {tip.hi}"
    draft = _draft(user, said, en, hi)
    from . import act, suggest  # noqa: PLC0415 — act builds on this module's neighbours

    try:
        act.record_exchange(user, said, en, hi)  # the thread knows what was just asked and said
        if focus:
            act.set_focus(user, focus["id"], focus["scope"], focus["title"])  # "isko 11 baje kar do" next means it
        if tip and not offer:
            suggest.remember(user, tip)
            if tip.offer is not None:
                # The question it ends with is his open question now: "haan" next carries it out (core/lanes.py offer_answer).
                suggest.keep_offer(user, tip.offer, draft["speak_text"])
    except Exception:  # noqa: BLE001 — the answer stands even when the bookkeeping fails
        log.exception("quick answer could not be recorded")
    log.info("quick answer (%s): %r", shape or "read", draft["speak_text"][:100])
    return draft
