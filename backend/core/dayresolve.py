"""Which day a day word means (28 Nov 2026): "kal" is yesterday or tomorrow, "parso" two days either way, by the
TENSE of the sentence, never by the model's arithmetic. Pure functions with a fixed clock, so every rule has a test.

The order of the rules:
  1. explicit words: "beete hue / pichhle / guzre kal" = past, "aane wale / agle kal" = future;
  2. a change to the diary (a move, a new item, a reminder) is always ahead;
  3. tense markers in the sentence, Roman or Devanagari: thi/tha/hui/gaya/kaisi rahi/kya hua = past, hai/hogi/
     karni hai/rakh do/kar do = future;
  4. a short follow-up ("aur parso?") keeps the direction of the last day word resolved; "nahi, beeta hua" flips it;
  5. a question with no tense marker ("kal pehli meeting kiske saath", "kal kitni meetings": the phone often drops the
     "hai") asks about what is planned: ahead (10 Dec 2026, after such a question went to yesterday by rule 6);
  6. still unknown: the side of the diary that has items; neither or both: ahead.
Late at night (00:00-04:00) "kal" ahead means the day that is dawning, which is today's date. Weekday names go to the
next such day ahead, or the last one behind, by the same tense."""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAY_WORDS = {
    "monday": 0, "somvar": 0, "somwar": 0, "सोमवार": 0,
    "tuesday": 1, "mangalvar": 1, "mangalwar": 1, "मंगलवार": 1,
    "wednesday": 2, "budhvar": 2, "budhwar": 2, "बुधवार": 2,
    "thursday": 3, "guruvar": 3, "guruwar": 3, "brihaspativar": 3, "गुरुवार": 3, "बृहस्पतिवार": 3,
    "friday": 4, "shukravar": 4, "shukrawar": 4, "शुक्रवार": 4,
    "saturday": 5, "shanivar": 5, "shaniwar": 5, "शनिवार": 5,
    "sunday": 6, "ravivar": 6, "raviwar": 6, "itvar": 6, "रविवार": 6, "इतवार": 6,
}
# Day words and how far they reach, ahead or behind (the sign comes from the tense).
DAY_WORDS = {"aaj": 0, "today": 0, "आज": 0, "kal": 1, "कल": 1, "tomorrow": 1, "yesterday": -1, "parso": 2, "parson": 2, "परसों": 2,
             "narso": 3, "नरसों": 3, "day after tomorrow": 2, "day before yesterday": -2}
_EXPLICIT_PAST = re.compile(r"\b(beete?\s*hue?|beeta|bita|pichh?l[ea]|guzr[ae]|jo\s+gaya|jo\s+gayi|last)\b|बीते|बीता|पिछल[ाे]|गुज़?र[ाे]", re.IGNORECASE)
_EXPLICIT_FUTURE = re.compile(r"\b(aane?\s*wal[aei]|agl[ea]|next|coming)\b|आने\s*वाल[ाेी]|अगल[ाे]", re.IGNORECASE)
_PAST = re.compile(r"\b(thi|tha|the|thin|hui|hua|hue|gaya|gayi|gaye|gai|raha\s+tha|rahi\s+thi|kaisi\s+rahi|kaisa\s+raha|kya\s+hua|kiya|kiye|ki\s+thi|"
                   r"attend\s+ki|mila\s+tha|mile\s+the|was|were|did|went|happened)\b|थी|था|थे|थीं|हुई|हुआ|हुए|गया|गई|गए|रही\s+थी|रहा\s+था|किया|किए|कैसी\s+रही|क्या\s+हुआ",
                   re.IGNORECASE)
_FUTURE = re.compile(r"\b(hai|hain|h|hogi|hoga|honge|hongi|karni|karna|karne|karun|karunga|rakh|rakho|rakhna|lagao|lagana|set|bhej|bhejo|bhejna|"
                     r"de\s+do|kar\s+do|yaad\s+dilana|remind|schedule|will|is|are|shall|plan)\b|है|हैं|होगी|होगा|होंगे|करनी|करना|करने|रख|रखो|रखना|लगाओ|भेजो|याद\s+दिला",
                     re.IGNORECASE)
_FLIP_PAST = re.compile(r"\b(nahi|nhi|no)\b.*(beet|pichh?l|guzr|gaya|tha|thi)|नहीं.*(बीत|पिछल|गया|था|थी)", re.IGNORECASE)
_FLIP_FUTURE = re.compile(r"\b(nahi|nhi|no)\b.*(aane|agl|next|wala)|नहीं.*(आने|अगल)", re.IGNORECASE)
# A question's words: with no tense marker beside them, the question is about what is planned (rule 5).
_QUESTION = re.compile(r"\b(kab|kis|kiske|kiska|kiski|kya|kitn[aei]|kaun|kaunsi|kaunsa|konsi|konsa|when|who|whom|what|which|how many|how much)\b"
                       r"|कब|किस|किसके|किसका|किसकी|क्या|कितन[ेाी]|कौन", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-zऀ-ॿ]+(?:\s+[A-Za-zऀ-ॿ]+)?")


@dataclass
class DayResolution:
    word: str            # the day word as said ("kal", "parso", "Monday")
    date: date
    direction: str       # "past" | "future" | "today"
    basis: str           # what decided it: explicit | write | tense:past | tense:future | follow_up | flip | items | default | late_night | weekday
    say_date: bool = True  # the reply should name the weekday or date (a relative word was used)

    @property
    def weekday(self) -> str:
        return WEEKDAYS[self.date.weekday()].capitalize()

    def as_dict(self) -> dict:
        return {"word": self.word, "date": self.date.isoformat(), "weekday": self.weekday, "direction": self.direction, "basis": self.basis}


def _tokens(text: str) -> str:
    return " " + " ".join(re.findall(r"[A-Za-zऀ-ॿ]+", (text or "").casefold())) + " "


def day_words(text: str) -> list[tuple[str, int]]:
    """The day words in the sentence with their reach, longest match first, each once ("beete hue kal" is one word)."""
    low = _tokens(text)
    found: list[tuple[str, int]] = []
    for word, reach in sorted(DAY_WORDS.items(), key=lambda kv: -len(kv[0])):
        if f" {word} " in low and not any(word in w for w, _r in found):
            found.append((word, reach))
    for word, idx in WEEKDAY_WORDS.items():
        if f" {word} " in low and not any(w == word for w, _r in found):
            found.append((word, 100 + idx))  # a weekday, told apart by the reach
    return found


def direction_of(text: str, prev: DayResolution | None, is_write: bool) -> tuple[str, str]:
    """(past|future|unknown, basis) for the sentence, by the rules in the module's docstring (items not consulted)."""
    low = text or ""
    if _FLIP_PAST.search(low) and prev is not None:
        return "past", "flip"
    if _FLIP_FUTURE.search(low) and prev is not None:
        return "future", "flip"
    if _EXPLICIT_PAST.search(low):
        return "past", "explicit"
    if _EXPLICIT_FUTURE.search(low):
        return "future", "explicit"
    if is_write:
        return "future", "write"
    past, future = bool(_PAST.search(low)), bool(_FUTURE.search(low))
    if past and not future:
        return "past", "tense:past"
    if future and not past:
        return "future", "tense:future"
    if past and future:
        # Both ("kal jo meeting thi wo kab hai"): the first marker in the sentence carries the question.
        return ("past", "tense:past") if _PAST.search(low).start() < _FUTURE.search(low).start() else ("future", "tense:future")
    words = len(re.findall(r"[A-Za-zऀ-ॿ]+", low))
    if prev is not None and words <= 4 and prev.direction in ("past", "future"):
        return prev.direction, "follow_up"
    if _QUESTION.search(low):
        return "future", "question"
    return "unknown", "unknown"


def resolve_day(said: str, now: datetime, prev: DayResolution | None = None,
                has_items: Callable[[date], bool] | None = None, is_write: bool = False) -> list[DayResolution]:
    """Every day word in the sentence, resolved to a date. `now` is local time (Asia/Kolkata); `has_items(day)` says
    whether the diary holds anything on a day (used only when the tense says nothing); `is_write` = the sentence
    changes the diary."""
    today = now.date()
    out: list[DayResolution] = []
    found = day_words(said)
    if not found:
        return out
    direction, basis = direction_of(said, prev, is_write)
    for word, reach in found:
        if reach >= 100:  # a weekday name
            idx = reach - 100
            if direction == "unknown":
                direction, basis = "future", "default"
            delta = (idx - today.weekday()) % 7
            if direction == "past":
                delta = delta - 7 if delta > 0 else -7
                if idx == today.weekday():
                    delta = -7
            out.append(DayResolution(word, today + timedelta(days=delta), direction, f"weekday:{basis}"))
            continue
        if reach == 0:
            out.append(DayResolution(word, today, "today", "today", say_date=False))
            continue
        if reach < 0:  # "yesterday", "day before yesterday": the word itself says past
            out.append(DayResolution(word, today + timedelta(days=reach), "past", "explicit"))
            continue
        if word in ("tomorrow", "day after tomorrow"):
            out.append(DayResolution(word, today + timedelta(days=reach), "future", "explicit"))
            continue
        d, b = direction, basis
        if d == "unknown":
            ahead, behind = today + timedelta(days=reach), today - timedelta(days=reach)
            if has_items is not None:
                a, p = bool(has_items(ahead)), bool(has_items(behind))
                if a != p:
                    d, b = ("future", "items") if a else ("past", "items")
            if d == "unknown":
                d, b = "future", "default"
        if d == "future":
            if reach == 1 and now.hour < 4:
                out.append(DayResolution(word, today, "future", "late_night"))  # the day dawning is today's date
                continue
            out.append(DayResolution(word, today + timedelta(days=reach), "future", b))
        else:
            out.append(DayResolution(word, today - timedelta(days=reach), "past", b))
    return out


def names_the_day(reply: str, r: DayResolution) -> bool:
    """Whether a reply names the resolved day: its date number, its weekday (English or Hindi), or today/aaj."""
    low = (reply or "").casefold()
    if r.direction == "today":
        return True
    day_num = str(r.date.day)
    weekday_en = WEEKDAYS[r.date.weekday()]
    weekday_hi = {0: "सोमवार", 1: "मंगलवार", 2: "बुधवार", 3: "गुरुवार", 4: "शुक्रवार", 5: "शनिवार", 6: "रविवार"}[r.date.weekday()]
    return bool(re.search(rf"(?<!\d){day_num}(?!\d)", low)) or weekday_en in low or weekday_hi in reply or \
        (r.direction == "future" and r.word in ("kal", "कल") and ("beete" not in low and ("kal " in low or "कल" in reply)))
