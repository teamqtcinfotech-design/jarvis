"""What the brain's read tools would be asked for anyway, fetched BEFORE the model reads the sentence (28 Nov 2026).

A plain question used to cost two model rounds: one to ask for a tool, one to answer from it (8-12 s on the phone).
Here the sentence is scanned for the people, days and things it names, the same lookups the model would call
(core/ask.py) run at once with a deadline, and what they brought is put in front of the model with the sentence, so
"Gauri ka number", "kal ki pehli meeting", "Ankur Sir ke tasks kab diye the" or "staff list dikhao" are answered in
one round. This decides nothing and says nothing: it only fetches. What it could not finish in time is marked
incomplete, and the model calls the tool for it as before; what it found wrong or extra costs nothing but tokens.

Threads: the lookups run in a small pool with a deadline (JARVIS_EVIDENCE_THREADS); under the test runner they run
in line, since a test's rows live in one transaction other threads cannot see."""
import hashlib
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from time import monotonic

from django.conf import settings
from django.db import close_old_connections

from . import ask, dayresolve, services
from .models import Contact, StaffMember

log = logging.getLogger("jarvis.act")

LOCAL_SECONDS = 0.6     # the diary, the staff card, a search: the server's own rows
PANEL_SECONDS = 1.2     # a person's panel tasks come from the panel: a little longer, never the whole turn
MAX_PEOPLE = 3
MAX_DAYS = 2
MAX_ITEMS = 2
MAX_CHARS = 12000       # the evidence block, cut (the tools stay for more); sent once per thread while it holds, so a full day fits

_WORD = re.compile(r"[A-Za-zऀ-ॿ][A-Za-zऀ-ॿ'.-]*")
_HONORIFICS = {"sir", "ji", "sahab", "saab", "madam", "ma'am", "bhai", "didi", "mr", "mrs", "ms", "dr", "sahib"}
_STOP = {"ko", "ka", "ki", "ke", "se", "me", "mein", "par", "pe", "aur", "ya", "hai", "hain", "tha", "the", "thi", "kya", "kab", "kaun",
         "kaunsi", "kaunsa", "kitne", "kitna", "mera", "meri", "mere", "mujhe", "main", "mai", "apna", "apni", "wala", "wali", "wale",
         "batao", "bata", "do", "dedo", "karo", "kar", "kardo", "hata", "bhejo", "bhej", "dikhao", "dikha", "list", "task", "tasks",
         "meeting", "meetings", "call", "number", "phone", "email", "mail", "the", "and", "for", "with", "what", "who", "when", "show",
         "tell", "give", "send", "please", "okay", "ok", "haan", "nahi", "abhi", "aaj", "kal", "parso", "today", "tomorrow", "yesterday",
         "staff", "team", "sab", "sabhi", "sabka", "sabko", "log", "logo", "logon", "bhi", "toh", "to", "woh", "wo", "yeh", "ye", "is",
         "us", "isko", "usko", "iska", "uska", "iski", "uski", "baje", "time", "din", "first", "pehli", "pehla", "last", "next", "agli"}
_NAME_MARK = re.compile(r"([A-Za-zऀ-ॿ]{3,})\s+(?:ji|sir|sahab|saab|madam|wali|wala|wale|जी|सर|साहब|साब|वाली|वाला|वाले|मैडम)(?![ऀ-ॿ\w])",
                        re.IGNORECASE)
_STAFF_WORDS = re.compile(r"\b(staff|team|employees?|department|kaun kaun|kitne log|sab log|sabhi log|log kaun"
                          # a post or a department named instead of a person ("Director ka naam", "HR mein kaun"; his turn of 29 Nov 2026
                          # "डायरेक्टर का नाम क्या है" took a search round): the staff list carries every designation
                          r"|directors?|managers?|accountants?|executives?|coordinators?|developers?|heads?|leads?|reception|admin|accounts|hr|ca|pa|"
                          r"sales|logistics|operations|franchise|customer care)\b"
                          r"|स्टाफ|स्टाफ़|टीम|कर्मचारी|सब लोग|कौन कौन|कितने लोग|डायरेक्टर|डाइरेक्टर|मैनेजर|अकाउंटेंट|एग्ज़िक्यूटिव|एग्जीक्यूटिव|कोऑर्डिनेटर|"
                          r"डेवलपर|रिसेप्शन|एडमिन|अकाउंट्स|एचआर|सीए|पीए|सेल्स|लॉजिस्टिक्स|ऑपरेशन|फ्रैंचाइज़|फ्रेंचाइज़|कस्टमर केयर",
                          re.IGNORECASE)

# Devanagari to Latin, roughly, for matching a transcribed name against the Latin directory ("गौरी" ~ "GAURI", "निक्की"
# ~ "NIKKI"): consonants, matras, the inherent "a" between consonants, the final schwa dropped as Hindi speaks it.
_DEV_VOWELS = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऋ": "ri",
               "ऑ": "o", "ऍ": "e"}
_DEV_MATRAS = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ृ": "ri", "ॉ": "o", "ॅ": "e"}
_DEV_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th",
             "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "bh",
             "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h", "क़": "q", "ख़": "kh", "ग़": "g",
             "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f", "ळ": "l"}
_DEV_SIGNS = {"ं": "n", "ँ": "n", "ः": "h"}


def latin(word: str) -> str:
    """A Devanagari word in rough Latin letters (a Latin word comes back as it is, lower-cased)."""
    if not re.search(r"[ऀ-ॿ]", word or ""):
        return (word or "").casefold()
    out: list[str] = []
    chars = [c for c in word if c != "़"]
    i = 0
    while i < len(chars):
        c = chars[i]
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        if c in _DEV_VOWELS:
            out.append(_DEV_VOWELS[c])
        elif c in _DEV_CONS:
            out.append(_DEV_CONS[c])
            # the inherent "a": sounded between two consonants, silent at the end and before a matra or a virama — and
            # silent in the middle of a word when the next consonant carries its own vowel, as Hindi speaks it
            # ("मानसी" = mansi, "कमलेश" = kamlesh, "अनमोल" = anmol; 10 Dec 2026), but never after the first letter
            # ("मनोज" = manoj, "रमेश" = ramesh)
            after = chars[i + 2] if i + 2 < len(chars) else ""
            if nxt and nxt in _DEV_CONS and not (i > 0 and after in _DEV_MATRAS):
                out.append("a")
        elif c in _DEV_MATRAS:
            out.append(_DEV_MATRAS[c])
        elif c in _DEV_SIGNS:
            out.append(_DEV_SIGNS[c])
        # a virama ("्") joins consonants: nothing is written for it
        i += 1
    return "".join(out)


_SOUND_STEPS = (("sh", "s"), ("ch", "c"), ("ph", "f"), ("x", "ks"), ("q", "k"), ("w", "v"), ("z", "j"),
                ("ai", "e"), ("ae", "e"), ("ei", "e"), ("ea", "e"), ("ee", "i"), ("au", "o"), ("ou", "o"), ("oo", "u"))


def sounds(word: str) -> str:
    """A name reduced to how it sounds, so two spellings of one heard word meet (29 Nov 2026: Mehta came through
    speech recognition as "मैता", and neither the people nor the search knew him): aspirates lose their h (kh→k,
    Mehta→Meta), vowel pairs become one (ai→e), doubles become one (Khanna→Kana), a y between vowels goes (Priya→Pria).
    A final a stays: Amit and Amita are two people."""
    w = latin(word)
    for a, b in _SOUND_STEPS:
        w = w.replace(a, b)
    w = re.sub(r"(?<=.)h", "", w)
    w = re.sub(r"(?<=[aeiou])y(?=[aeiou]|$)", "", w)
    return re.sub(r"(.)\1+", r"\1", w)


def _bones(word: str) -> str:
    """The consonants of a name's sound, digits dropped: an English word written in Devanagari gets its vowels wrong
    ("डेवलपर" → devalapar, "Developer2"), the consonants stay."""
    return re.sub(r"[aeiou0-9]", "", sounds(word))


def _same_name(word: str, part: str) -> bool:
    """A spoken word against one word of a name: the same, a prefix of it, close enough once both are Latin, the same
    sound (sounds()), or the same consonants when there are at least four of them (_bones)."""
    from difflib import SequenceMatcher  # noqa: PLC0415
    w, p = latin(word), latin(part)
    if not w or not p:
        return False
    if w == p or (len(w) >= 4 and p.startswith(w)):
        return True
    if len(w) < 4:
        return False
    if SequenceMatcher(None, w, p).ratio() >= 0.78 or sounds(w) == sounds(p):
        return True
    bones = _bones(w)
    return len(bones) >= 4 and bones == _bones(p)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
             "somvar", "mangalvar", "budhvar", "guruvar", "shukravar", "shanivar", "ravivar")


def _tokens(text: str) -> list[str]:
    return [w.casefold().strip(".'-") for w in _WORD.findall(text or "")]


def _by_surname_only(text: str, name: str) -> bool:
    """True when the sentence meets a two-word name only through its last word ("Gupta ji" for Neha Gupta)."""
    parts = [p for p in _tokens(name) if p not in _HONORIFICS and len(p) >= 3]
    if len(parts) < 2:
        return False
    words = [w for w in _tokens(text) if len(w) >= 3 and w not in _STOP and w not in _HONORIFICS]
    hits = {i for i, p in enumerate(parts) for w in words if _same_name(w, p)}
    return hits == {len(parts) - 1}


_WAITING_WORDS = re.compile(r"\b(alerts?|updates?|notifications?|messages?|reminders?|kya\s+aaya|aaye\s+(the|hain)|waiting|pending\s+requests?)\b"
                            r"|अलर्ट|अपडेट|नोटिफ़?िकेशन|मैसेज|मेसेज|संदेश|रिमाइंडर|क्या\s+आया|आए\s+(थे|हैं)", re.IGNORECASE)


def names_match(said: str, name: str) -> bool:
    """A name as spoken (any script, a slip of the microphone, an honorific around it) against a name as saved:
    true when a word of one is a word of the other (_same_name). Contact names are encrypted at rest, so this is the
    only way a saved contact is ever found (1 Dec 2026: "आकाश ka number" never met the contact "Aakash" — the
    database was asked to search inside scrambled text, and the letters were in two scripts)."""
    words = [w for w in _tokens(said) if len(w) >= 3 and w not in _STOP and w not in _HONORIFICS]
    parts = [p for p in _tokens(name) if p not in _HONORIFICS and len(p) >= 3]
    return any(_same_name(w, p) for p in parts for w in words)


def _people_named(text: str, user=None) -> list[str]:
    """The team members, staff and (for this speaker) saved contacts the sentence names, by a word that is a word of
    their name (never guessed)."""
    words = [w for w in _tokens(text) if len(w) >= 3 and w not in _STOP and w not in _HONORIFICS]
    if not words:
        return []
    found: list[str] = []
    names = [u.spoken_name for u in services.team()] + list(StaffMember.objects.filter(active=True).values_list("name", flat=True))
    if user is not None:
        names += [c.name for c in Contact.objects.filter(owner=user)[:services.CONTACT_LIMIT]]
    for name in names:
        parts = [p for p in _tokens(name) if p not in _HONORIFICS and len(p) >= 3]
        if any(_same_name(w, p) for p in parts for w in words) and name not in found:
            found.append(name)
    return found[:MAX_PEOPLE]


_WRITE_WORDS = re.compile(r"\b(rakh|rakho|rakhna|rkh|rkho|kar\s+do|kar\s+de|kar\s+lo|kardo|karde|karo|kro|kr\s+do|krdo|bhej|bhejo|behjo|bhrjo|lagao|lagana|lgao|"
                          r"set|schedule|fix|book|yaad\s+dila|remind|cancel|hata|move|shift|reschedule|aage|peeche|badal|change|add|daal|bana)\b"
                          r"|रख|रखो|कर\s+दो|करो|भेज|लगाओ|शेड्यूल|याद\s+दिला|हटा|बदल|डाल", re.IGNORECASE)


def days_resolved(t) -> list[dayresolve.DayResolution]:
    """The day words of the sentence as dates (core/dayresolve.py): by the tense, a short follow-up by the last day
    word resolved (BrainRefs.last_day), and with nothing said, the side of the diary that has items."""
    text = t.text
    prev = None
    last = getattr(getattr(t, "state", None), "last_day", None)
    if isinstance(last, dict) and last.get("date") and last.get("direction"):
        try:
            prev = dayresolve.DayResolution(str(last.get("word") or ""), dayresolve.date.fromisoformat(last["date"]), str(last["direction"]), str(last.get("basis") or ""))
        except ValueError:
            prev = None
    f = t.facts
    days_with_items = {str(i.get("due_date") or "")[:10] for i in f.own() if i.get("due_date")} | \
        {str(i.get("due_at") or "")[:10] for i in f.own() if i.get("due_at")}
    resolved = dayresolve.resolve_day(text, f.now, prev=prev, has_items=lambda d: d.isoformat() in days_with_items,
                                      is_write=bool(_WRITE_WORDS.search(text)))
    return resolved[:MAX_DAYS]


def _things_named(text: str, people: list[str]) -> list[str]:
    """"Sharma ji wali", "Mehta sahab": a name marked as a person's that is nobody on the team or the staff: the
    item it names is searched for (a meeting, a call, a task with that name in it)."""
    known = {latin(p) for name in people for p in _tokens(name)}
    out: list[str] = []
    for m in _NAME_MARK.finditer(text or ""):
        word = latin(m.group(1))  # the search runs over Latin titles ("Meeting with Sharma ji"), so a Devanagari name is written out
        if word in _STOP or word in _HONORIFICS or word in known or any(word == w for w in out):
            continue
        out.append(word)
    return out[:MAX_ITEMS]


def jobs(t) -> list[tuple[str, str, object, bool]]:
    """(key, label, lookup, external): the lookups worth running for this sentence, the model's own tools."""
    text = t.text
    f = t.facts
    out: list[tuple[str, str, object, bool]] = []
    people = _people_named(text, getattr(t, "user", None))
    for name in people:
        if _by_surname_only(text, name):
            # "Gupta ji ke saath meeting" matched staff member Neha Gupta by her surname alone (the bank, 29 Nov 2026:
            # the brain then set a staff meeting with her instead of his own meeting with an outside Gupta ji).
            out.append((f"person:{name}", name, (lambda n=name: {**ask._person(f, {"name": n}),  # noqa: SLF001
                        "matched_on": "surname only: a '<surname> ji' is usually an outside person, not this staff member"}), True))
        else:
            out.append((f"person:{name}", name, (lambda n=name: ask._person(f, {"name": n})), True))  # noqa: SLF001
    for r in getattr(t, "days", None) or []:
        iso = r.date.isoformat()
        out.append((f"diary:{r.word}", r.word, (lambda d=iso: ask._diary(f, {"day": d})), False))  # noqa: SLF001
    if _STAFF_WORDS.search(text):
        out.append(("staff", "staff", (lambda: ask._staff(f, {})), False))  # noqa: SLF001
    if _WAITING_WORDS.search(text):
        # Alerts, updates, messages, what came: his four turns of 29 Nov 2026 each took a tool round for the waiting list.
        out.append(("waiting", "waiting", (lambda: ask._waiting(f, {})), False))  # noqa: SLF001
    for words in _things_named(text, people):
        out.append((f"search:{words}", words, (lambda w=words: ask._search(f, {"words": w})), False))  # noqa: SLF001
    return out


# ---------------------------------------------------------------------------- the lookups run while he is still talking
# His rule (30 Nov 2026): the words go to the server as they come; when he stops, the model starts at once. The live
# line's relay calls warm() with the partial transcript every second or so; the day's facts (the dashboard) and the
# lookups the words so far name are done by the time the sentence ends, and the turn takes them from here. One
# entry per person, consumed by the next turn, dropped after WARM_SECONDS or after a write (a stale fact is worse
# than a slow one).
WARM_SECONDS = 15
_warm: dict[int, dict] = {}
_warm_lock = threading.Lock()


class _Partial:
    """Enough of a turn for jobs() and days_resolved(): the words so far and the facts."""

    def __init__(self, user, text: str, facts):
        self.user, self.text, self.facts = user, text, facts
        self.days: list = []
        self.state = None


def warm(user, text: str, include_private: bool = True) -> dict:
    """Run what the words so far call for and keep it for the turn that follows. Returns what was done (for the log)."""
    started = monotonic()
    text = " ".join(text.split())
    with _warm_lock:
        entry = _warm.get(user.id)
        fresh = entry if entry and monotonic() - entry["at"] < WARM_SECONDS and entry["private"] == include_private else None
    facts = fresh["facts"] if fresh else ask._Facts(user, include_private)  # noqa: SLF001
    results = dict(fresh["results"]) if fresh else {}
    facts.dash  # noqa: B018 — the day's data, built now so the turn finds it ready
    p = _Partial(user, text, facts)
    try:
        p.days = days_resolved(p)
    except Exception:  # noqa: BLE001 — the day words are resolved again by the turn itself
        p.days = []
    work = [job for job in jobs(p) if job[0] not in results]
    if work:
        got, _fetched, _late = run_jobs(work)
        results.update(got)
    with _warm_lock:
        _warm[user.id] = {"at": fresh["at"] if fresh else monotonic(), "private": include_private, "facts": facts, "results": results, "text": text}
    done = {"keys": sorted(results), "ms": int((monotonic() - started) * 1000), "new": [k for k, *_r in work]}
    log.info("act warm: %s in %d ms (new: %s)", ", ".join(done["keys"]) or "the day's facts", done["ms"], ", ".join(done["new"]) or "none")
    return done


def take_warm(user, include_private: bool) -> dict | None:
    """The warm entry for this person, once: the turn that starts now owns it."""
    with _warm_lock:
        entry = _warm.pop(user.id, None)
    if not entry or monotonic() - entry["at"] >= WARM_SECONDS or entry["private"] != include_private:
        return None
    return entry


def forget(user) -> None:
    """After a write: whatever was warmed describes the world before it."""
    with _warm_lock:
        _warm.pop(user.id, None)


def run_jobs(work: list, threads: bool | None = None) -> tuple[dict, list[str], list[str]]:
    """Every lookup run, in threads with a deadline or in line: (results by key, the labels fetched, the labels that
    did not finish in time). A lookup that fails is a fact for the model ({"error": ...}), never the turn's end."""
    threads = settings.JARVIS_EVIDENCE_THREADS if threads is None else threads
    results: dict = {}
    fetched: list[str] = []
    late: list[str] = []
    if not work:
        return results, fetched, late

    def guarded(fn):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — one failed lookup must not cost the turn; the model is told
            return {"error": f"the lookup failed on the server: {type(exc).__name__}"}
        finally:
            if threads:
                close_old_connections()

    if not threads:
        for key, label, fn, _external in work:
            results[key] = guarded(fn)
            fetched.append(label)
        return results, fetched, late
    pool = ThreadPoolExecutor(max_workers=min(6, len(work)), thread_name_prefix="jarvis-evidence")
    futures = {pool.submit(guarded, fn): (key, label, external) for key, label, fn, external in work}
    started = monotonic()
    wait([f for f, (_k, _l, external) in futures.items() if not external], timeout=LOCAL_SECONDS)
    remaining = PANEL_SECONDS - (monotonic() - started)
    if remaining > 0:
        wait([f for f in futures if not f.done()], timeout=remaining)
    for future, (key, label, _external) in futures.items():
        if future.done():
            results[key] = future.result()
            fetched.append(label)
        else:
            late.append(label)
    pool.shutdown(wait=False)
    return results, fetched, late


_EVIDENCE_MARKS = re.compile(r'<evidence [^>]*\bmarks="([^"]*)"')


_VOLATILE = {"now", "free"}  # the clock, and the free windows that move with it: never a reason to send a day again


def _still(value):
    if isinstance(value, dict):
        return {k: _still(v) for k, v in value.items() if k not in _VOLATILE}
    if isinstance(value, list):
        return [_still(v) for v in value]
    return value


def _mark(value) -> str:
    """A result's mark, as compared across turns: the same facts in the same order, without the parts that move by
    themselves, hashed short (the block itself may be cut at MAX_CHARS, so the mark rides in the tag)."""
    fixed = json.dumps(_still(value), ensure_ascii=False, default=str, sort_keys=True)
    return hashlib.sha1(fixed.encode("utf-8")).hexdigest()[:10]


def given_earlier(thread: list | None) -> dict[str, str]:
    """The mark each evidence key last carried in the thread the model reads, so a turn sends only what changed:
    29 Nov 2026, "aaj" in nearly every sentence put the whole day's list into the thread again each time (7,500
    characters a turn), and the round grew from 3.7 s to 6.5 s within twelve turns."""
    out: dict[str, str] = {}
    for m in reversed(thread or []):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        for text in texts:
            for marks in _EVIDENCE_MARKS.findall(text):
                for part in marks.split(", "):
                    key, _eq, mark = part.rpartition("=")
                    if key and mark:
                        out.setdefault(key, mark)
    return out


def gather(t, thread: list | None = None) -> str:
    """The <evidence> block for the turn, or "" when the sentence names nothing worth fetching. The day words come
    first, each resolved to a date the model must use (its own arithmetic is never trusted). A lookup whose result is
    exactly what the thread already holds is named as unchanged instead of sent again (given_earlier)."""
    t.days = days_resolved(t)
    days = ""
    for r in t.days:
        flag = ' say_date="true"' if r.say_date else ""
        days += f'<day word="{r.word}" date="{r.date.isoformat()}" weekday="{r.weekday}" direction="{r.direction}" basis="{r.basis}"{flag}/>\n'
    work = jobs(t)
    if not work:
        return days.strip()
    started = monotonic()
    ready = getattr(t, "warm_results", None) or {}
    results = {k: ready[k] for k, _l, _f, _e in work if k in ready}
    fetched = [label for k, label, _f, _e in work if k in ready]
    got, more, late = run_jobs([job for job in work if job[0] not in ready])
    results.update(got)
    fetched += more
    marks = {k: _mark(v) for k, v in results.items()}
    earlier = given_earlier(thread)
    same = [k for k in results if earlier.get(k) == marks[k]]
    body = json.dumps({k: v for k, v in results.items() if k not in same}, ensure_ascii=False, default=str)
    # The compact brain (a small local model, 8 Dec 2026) gets less of it: settings.JARVIS_AI_EVIDENCE_CHARS when set.
    cap = int(getattr(settings, "JARVIS_AI_EVIDENCE_CHARS", 0) or 0) or MAX_CHARS
    if len(body) > cap:
        body = body[:cap] + " …(cut; the tools have the rest)"
    status = "complete" if not late else "incomplete: " + ", ".join(late) + " did not finish in time (call the tool)"
    unchanged = f' unchanged="{", ".join(same)}: exactly as given earlier in this thread, ids included"' if same else ""
    t.evidence = f"{', '.join(fetched)}{' | late: ' + ', '.join(late) if late else ''}"
    log.info("act evidence: %s in %.2f s%s%s%s", ", ".join(k for k, _l, _f, _e in work), monotonic() - started,
             "" if not late else f" (late: {', '.join(late)})", f" (unchanged: {', '.join(same)})" if same else "",
             f" (ready while he spoke: {', '.join(k for k in results if k in ready)})" if ready else "")
    return (f'{days}<evidence fetched_for="{", ".join(fetched + late)}" status="{status}" '
            f'marks="{", ".join(f"{k}={h}" for k, h in marks.items())}"{unchanged}>\n{body}\n</evidence>')
