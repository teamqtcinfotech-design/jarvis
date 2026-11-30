"""Questions the clock answers (30 Nov 2026): the date, the day, the time.

His test: "aaj kya tarikh hai" took the whole brain round (five to seven seconds) for a fact the server has in hand.
These few shapes are answered here in a millisecond, in his language, and never reach the model. Only a sentence
that is nothing but the question matches: "meeting kitne baje hai" is about the meeting and goes to the brain.
"""
import re

from . import organise, timeutils as tu

_LEAD = re.compile(r"^(?:(?:hey|hi|hello|ok|okay|ji|sir|jarvis|billy|toh|to|accha|achha|aur|and|batao|bataiye|bata do|tell me|मुझे|बताओ|बताइए|जी|सर|तो|अच्छा)\s*[,]?\s*)+")
_TAIL = re.compile(r"(?:\s*(?:batao|bataiye|bata do|bolo|please|na|zara|sir|ji|जरा|ज़रा|बताओ|बताइए|बोलो|सर|जी))+$")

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

_HI_MONTHS = ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
_HI_DAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]


def _plain(said: str) -> str:
    s = re.sub(r"['’]", "", said.lower())   # "what's" stays one word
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
    return (en, f"अभी {tu.fmt_time_hi(now)} हैं।")


def answer(user, said: str) -> dict | None:
    """The draft the phone and the voice line already act on, or None when this is not a clock question."""
    kind = kind_of(said)
    if not kind:
        return None
    en, hi = lines_for(kind)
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
