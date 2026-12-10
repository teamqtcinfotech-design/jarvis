"""His phone's Hinglish spellings, read as the words they are (10 Dec 2026). The lanes (core/quick.py, core/orders.py,
core/lanes.py) know "kal subah 10 baje Mansi ke saath meeting schedule karo"; the phone wrote "kl subah 10 bje ki mansi k
saath meeting schedule kro", and the sentence went to the model for ten seconds. Every lane reads its sentence through
normalise() first, so one table covers every shape.

Only whole Latin words change, and only lowercase or Capitalised ones: an all-caps word is an acronym (PR, GST) and a
single capital letter is an initial (R K Sharma), and both stay. Devanagari is never touched (the shapes carry it)."""
import re

# word as the phone writes it -> the word
WORDS = {
    # days and times
    # "cal" is how the recogniser writes कल (10 Dec 2026: "meri cal kitni meeting hai" was read as the calendar, today)
    "kl": "kal", "cal": "kal", "aj": "aaj", "prso": "parso", "abi": "abhi", "subh": "subah", "dophar": "dopahar", "bje": "baje",
    # verbs
    "kro": "karo", "krdo": "kar do", "kardo": "kar do", "krna": "karna", "kr": "kar", "krke": "karke",
    "rkho": "rakho", "rkh": "rakh", "rakhdo": "rakh do", "rkhdo": "rakh do", "rkhna": "rakhna",
    "lgao": "lagao", "lga": "laga", "lgado": "laga do", "lagado": "laga do",
    "btao": "batao", "bta": "bata", "btado": "bata do", "btana": "batana", "btaiye": "bataiye", "btaye": "bataiye",
    "bhejdo": "bhej do", "behjo": "bhejo", "bhrjo": "bhejo", "bhjo": "bhejo", "bhejdena": "bhej dena",
    "dedo": "de do", "rhe": "rahe", "rha": "raha", "rhi": "rahi", "hu": "hoon", "hun": "hoon",
    # small words
    "nhi": "nahi", "nhin": "nahin", "mjhe": "mujhe", "mje": "mujhe", "muje": "mujhe", "sbko": "sabko", "sb": "sab",
    "kb": "kab", "kyu": "kyun", "sath": "saath", "pr": "par", "h": "hai", "k": "ke", "m": "mein",
    # the app's own words
    "msg": "message", "mtg": "meeting", "mting": "meeting", "meting": "meeting", "meetng": "meeting", "nmbr": "number",
    "watsapp": "whatsapp", "whatsap": "whatsapp", "wtsapp": "whatsapp", "whatsup": "whatsapp", "whtsapp": "whatsapp", "watsap": "whatsapp",
    "whatsaap": "whatsapp", "wapp": "whatsapp",
    "schdule": "schedule", "shedule": "schedule", "scedule": "schedule", "sched": "schedule",
    "plz": "please", "pls": "please", "thnx": "thanks", "thanx": "thanks", "thx": "thanks",
}
# phrases first: a word that is only wrong beside another ("ke pass" = "ke paas"; "pass" alone is English)
PHRASES = [
    (re.compile(r"\b(?:ke|k)\s+(?:pass|paas|pas)\b", re.IGNORECASE), "ke paas"),
    (re.compile(r"\b(?:ke|k)\s+(?:sath|saath|sng|sang)\b", re.IGNORECASE), "ke saath"),
]
_TOKEN = re.compile(r"(?<![A-Za-z.'])([A-Za-z]+)(?![A-Za-z.'])")


def _word(m: re.Match) -> str:
    token = m.group(1)
    if token.isupper():  # PR, GST, a single initial
        return token
    low = token.lower()
    new = WORDS.get(low)
    if new is None:
        return token
    return new[0].upper() + new[1:] if token[0].isupper() else new


def normalise(text: str) -> str:
    """The sentence with the phone's spellings read as words; everything else exactly as it was."""
    s = text or ""
    for pattern, word in PHRASES:
        s = pattern.sub(word, s)
    return _TOKEN.sub(_word, s)
