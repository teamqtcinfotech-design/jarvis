"""The conversation brain for the phone's background listener (voice only, app closed).

One call per thing the user said: ``turn(user, text)`` returns what JARVIS should say and whether to
listen again. The server keeps a short, encrypted memory per user (last turns, the card waiting for a
yes/no, the options after "which one?", missed reminders it offered to read) and performs the action
itself when the user confirms — through the same service functions and permission checks as the API.
"""
import json
import logging
import re
from datetime import date, datetime, time, timedelta

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils import timezone

from . import actions, ai_brain, assistant, services
from . import lang as lang_mod
from . import timeutils as tu
from .assistant import TASK_ACTIONS
from .models import Alert, ConversationState, IntegrationCommand, PrivateTask, ReminderAck, SharedTask, Status, User
from .reminders import reminders_for
from .services import ServiceError

log = logging.getLogger("jarvis.conversation")

STATE_TTL = timedelta(minutes=10)
MAX_HISTORY = 8
CONFIRMABLE = TASK_ACTIONS | {"message", "accept_request", "decline_request", "complete", "remember", "change_task", "delete_task", "organise"}
# Where the model's own "done" line may be spoken. Work for the MD is not among them: the server's line says where it
# went ("it's on Sir's list"), which the model may still call a request.
AI_DONE_OK = {"private_task", "remember", "accept_request", "decline_request", "complete", "own_task"}
EMPTY = {"history": [], "pending": None, "choices": None, "offer": None,
         "last_view": None,  # the list JARVIS showed last (see services.remember_last_view); kept, not used here
         "last_done": None,  # what JARVIS saved a moment ago, for "undo" (see actions.remember_done); kept, not used here
         "asked": None}      # the reminder / alert the phone's background part just spoke and asked about


# ------------------------------------------------------------------ state
def _load(user: User) -> dict:
    row = ConversationState.objects.filter(user=user).first()
    if not row or timezone.now() - row.updated_at > STATE_TTL:
        return {**EMPTY, "history": []}
    try:
        data = json.loads(row.state_json or "{}")
    except ValueError:
        data = {}
    return {k: data.get(k, v if not isinstance(v, list) else []) for k, v in EMPTY.items()}


def _save(user: User, state: dict) -> None:
    # The list answered last and what was just saved are written by other parts during this turn (views, actions):
    # their newest copy is kept, never the one read at the start of the turn.
    row = ConversationState.objects.filter(user=user).first()
    try:
        current = json.loads(row.state_json or "{}") if row else {}
    except ValueError:
        current = {}
    state = {**state, **{k: current[k] for k in ("last_view", "last_done") if k in current}}
    if "last_done" not in current:
        state.pop("last_done", None)
    ConversationState.objects.update_or_create(
        user=user, defaults={"state_json": json.dumps(state, ensure_ascii=False, default=str)})


def reset(user: User) -> None:
    ConversationState.objects.filter(user=user).delete()


def _resp(show: str, speak: str = "", lang: str = "en", *, listen: bool = True, action: str = "") -> dict:
    return {"show": show, "say": speak or show, "say_lang": lang if speak else "en", "fallback": show,
            "listen": listen, "action": action}


def _twin(lang: str, hi: str) -> tuple[str, str]:
    """(speak, lang) for _resp: the Hindi twin when the person's language is Hindi, else the shown line itself."""
    return (hi, "hi") if lang == "hi" and hi else ("", "en")


# ------------------------------------------------------------------ describing what is waiting
def _heading(p: dict) -> str:
    pa = p.get("pa_name") or "your PA"
    return {
        "private_task": "Personal task", "pa_task": f"Task for {pa}", "pa_meeting": f"Meeting with {pa}",
        "person_task": f"Task for {pa}", "person_meeting": f"Meeting with {pa}", "own_task": "Your own work",
        "message": f"Message to {pa}",
        "delegation": f"Task for {(p.get('staff') or {}).get('name', 'a staff member')}",
        "team_delegation": f"Task for {(p.get('team') or {}).get('label', 'the team')}",
        "md_request": f"Task for {services.md_address()}", "pa_self_task": "Your own task",
        "accept_request": "Accept request", "decline_request": "Decline request",
        "complete": "Mark as done", "remember": "Remember this", "choose_destination": "Where should this go?",
        "change_task": "Change task", "delete_task": "Delete task", "organise": p.get("title") or "Change the team",
    }.get(p.get("action", ""), "JARVIS")


def _describe(p: dict) -> str:
    targets = p.get("targets") or ([p["target"]] if p.get("target") else [])
    what = p.get("memory_text") if p.get("action") == "remember" else (
        " + ".join(t["title"] for t in targets) if targets else p.get("title", ""))
    when = f", {p['due_label']}" if p.get("due_label") else ""
    who = f", for {p['staff']['name']}" if p.get("action") == "delegation" and p.get("staff") else ""
    change = f" ({assistant.describe_changes(p['changes'])})" if p.get("action") == "change_task" and p.get("changes") else ""
    return f"{_heading(p)}: {what}{when}{who}{change}"[:400]


def _slim(draft: dict) -> dict:
    return {k: v for k, v in draft.items() if k not in {"categories", "staff_candidates"}}


def _choices_for(draft: dict) -> dict | None:
    intent = {"complete": "complete_task", "accept_request": "accept_request", "decline_request": "decline_request",
              "change_task": "change_task", "delete_task": "delete_task"}.get(draft["action"])
    if intent and draft.get("target_candidates"):
        return {"intent": intent, "items": [{"id": c["id"], "title": c["title"]} for c in draft["target_candidates"][:10]]}
    return None


# ------------------------------------------------------------------ the turn
def turn(user: User, text: str, *, event: str = "", locked: bool = False, private_ok: bool = True,
         about: dict | None = None) -> dict:
    address, address_hi = services.address_of(user), services.address_hi_of(user)
    state = _load(user)
    if event == "reset":
        reset(user)
        return _resp("", listen=False, action="reset")
    if event == "wake":
        return _wake(user, state, address, private_ok)

    if event == "ask" and about and about.get("kind") == "offer":
        # The background part said only how many came ("Sir, ek reminder hai. Kya main bataun?", his rule, 26 Nov
        # 2026) and listens: a yes reads them, one at a time with their questions; a no leaves them and they come
        # back at the usual "later" time.
        items = [{k: str(i.get(k) or "")[:600] for k in ("kind", "key", "id", "title", "spoken")} | {"question": i.get("question") or None}
                 for i in (about.get("items") or []) if isinstance(i, dict)][:20]
        state["offer"] = {"question": str(about.get("question") or "")[:300], "items": items, "closed_app": True}
        state["asked"] = None
        state["history"].append({"role": "jarvis", "text": str(about.get("question") or "")[:300]})
        _save(user, state)
        return _resp("", listen=True, action="asking")
    if event == "ask" and about:
        # The background part has just spoken a reminder or an alert and its question; the next words answer it.
        state["asked"] = {k: str(about.get(k) or "")[:300] for k in ("kind", "key", "id", "title", "question")}
        state["history"].append({"role": "jarvis", "text": f"{about.get('title') or ''} {about.get('question') or ''}".strip()})
        _save(user, state)
        return _resp("", listen=True, action="asking")

    text = (text or "").strip()
    if not text:
        return _resp(f"{address}?", *_twin(lang_mod.current(user), f"जी {address_hi}?"), listen=True, action="nudge")
    state["history"].append({"role": "user", "text": text})
    pending, choices, offer, asked = state.get("pending"), state.get("choices"), state.get("offer"), state.get("asked")

    # "Kaun se?" / "dikhao" to "you're free till 1; shall I put them in?": the items are named now (the only way to show
    # them by voice alone), and the question stays open.
    if asked and asked.get("kind") == "alert" and asked.get("id") and _WHICH_ONES.search(text):
        titles = _place_titles(user, asked["id"])
        if titles:
            line = ", ".join(titles) + "."
            resp = _resp(line, line, "hi" if lang_mod.DEVANAGARI.search(line) else "en", listen=True, action="asking")
            state["history"].append({"role": "jarvis", "text": line})
            state["history"] = state["history"][-MAX_HISTORY:]
            _save(user, state)
            return resp
    # The answer to "Shall I tell Sir when you'll do it?", "Ring again, or give it to someone else?" or "Shall I give
    # it to someone else?": free words ("kal shaam tak", "Sunil ko de do"), read on their own (core/promises.py).
    if asked and asked.get("kind") == "alert" and asked.get("id"):
        out = _free_answer(user, asked, text)
        if out is not None and not out.get("handled"):
            state["asked"] = asked = None  # about something else: the sentence is understood as itself below
        elif out is not None:
            state["asked"] = {**asked, "question": out["ask"].get("en", "")} if out.get("ask") else None
            resp = _resp(out["show"], out["say"] if out["lang"] == "hi" else "", out["lang"], listen=True,
                         action="asking" if out.get("ask") else "saved")
            state["history"].append({"role": "jarvis", "text": resp["show"]})
            state["history"] = state["history"][-MAX_HISTORY:]
            _save(user, state)
            return resp

    # A plain yes or no to the count ("batao", "haan", "nahi", "baad mein") is taken here, never read by the model
    # (27 Nov 2026: "batao batao" came back as "kya bataun, mausam ke baare mein?").
    if offer and offer.get("closed_app") and not asked:
        yn = offer_answer(text)
        if yn == "yes":
            resp = _read_offered(state, offer, lang_mod.current(user), address, address_hi)
        elif yn == "no":
            state["offer"] = None
            resp = _leave_offered(user, offer, lang_mod.current(user))
        if yn:
            state["history"].append({"role": "jarvis", "text": resp["show"]})
            state["history"] = state["history"][-MAX_HISTORY:]
            _save(user, state)
            return resp

    previous, awaiting = "", ""
    if asked:
        awaiting = f'JARVIS asked: "{asked.get("question") or "Done, or remind you later?"}" about "{asked.get("title", "")}"'
    elif offer:
        awaiting = f'JARVIS asked: "{offer["question"]}" ({len(offer["items"])} reminders came while away)'
    elif pending:
        if pending.get("needs_clarification") or pending.get("action") == "choose_destination":
            previous = pending.get("transcript", "")
        else:
            awaiting = _describe(pending)
    # What JARVIS asked, as facts for the brain (27 Nov 2026): the count with its items, or the reminder's question.
    asked_ctx = None
    if offer and offer.get("closed_app"):
        asked_ctx = {"kind": "offer", "text": offer.get("question") or "",
                     "items": [{"id": (i.get("key") or ("alert:" + str(i.get("id") or ""))), "what": i.get("kind") or "reminder",
                                "title": i.get("title") or "", "question": i.get("question") if isinstance(i.get("question"), dict) else None}
                               for i in (offer.get("items") or []) if isinstance(i, dict)]}
    elif asked:
        asked_ctx = {"kind": "question", "text": asked.get("question") or "", "title": asked.get("title") or "",
                     "question": {"kind": "", "en": asked.get("question") or "Done, or remind you later?"}}
    draft = assistant.build_draft(user, text, previous, state["history"][:-1], awaiting, choices,
                                  include_private=private_ok, pending=pending if awaiting and not (offer or asked) else None,
                                  asked=asked_ctx)
    action = draft["action"]
    lang = draft.get("speak_lang", "en")
    speak = draft.get("speak_text") or draft["spoken_reply"]
    show = draft["spoken_reply"]
    said_in = draft.get("reply_language", "en")  # the language of this sentence: every line below follows it
    settles_offer = action in {"confirm_pending", "cancel_pending", "snooze", "read_some"}
    if offer and action != "confirm_pending" and not (offer.get("closed_app") and settles_offer):
        state["offer"] = None  # he asked for something else: the reminders stay in his list (a no to ONE read item keeps the rest)
    if asked and action not in {"confirm_pending", "cancel_pending", "snooze"}:
        state["asked"] = None  # he asked for something else: the reminder stays where it is

    if action == "snooze" and offer and offer.get("closed_app") and not asked:
        # "Baad mein" / "10 minute baad" to the count: all of them come back then.
        state["offer"] = None
        resp = _leave_offered(user, offer, said_in, until=datetime.fromisoformat(draft["snooze_until"]) if draft.get("snooze_until") else None)
    elif action == "snooze":
        until = datetime.fromisoformat(draft["snooze_until"])
        state["asked"] = None
        resp = _snooze(user, asked, until, show, speak, lang, said_in, address, address_hi)
    elif action == "read_some" and offer and offer.get("closed_app"):
        # "Sirf meetings wale" / "Nikki wala pehle": those first, the rest keep waiting.
        keys = [str(k) for k in (draft.get("read_keys") or [])]
        items = list(offer.get("items") or [])
        chosen = [i for k in keys for i in items if (i.get("key") or ("alert:" + str(i.get("id") or ""))) == k]
        rest = [i for i in items if i not in chosen]
        resp = _read_offered(state, {**offer, "items": chosen + rest}, said_in, address, address_hi, upto=len(chosen) or None)
    elif action == "confirm_pending":
        if asked:
            state["asked"] = None
            resp = _answer_asked(user, asked, True, address, address_hi, said_in)
        elif offer and offer.get("closed_app"):
            resp = _read_offered(state, offer, said_in, address, address_hi)
        elif offer:
            state["offer"] = None
            read = " ".join(i["spoken"] for i in offer["items"])
            resp = _resp(read, read, "hi" if lang_mod.DEVANAGARI.search(read) else "en", listen=True, action="read_missed")
        elif pending:
            state["pending"], state["choices"] = None, None
            resp = _execute(user, _with_overrides(pending, draft.get("overrides") or {}), address, said_in)
        else:
            resp = _resp(f"{address}, there's nothing waiting to be confirmed.",
                         *_twin(said_in, f"{address_hi}, कुछ भी कन्फ़र्म होने के लिए नहीं है।"), listen=True, action="answer")
    elif action == "cancel_pending" and asked:
        state["asked"] = None
        resp = _answer_asked(user, asked, False, address, address_hi, said_in)
    elif action == "cancel_pending" and offer and offer.get("closed_app"):
        # "Nahi": left alone now, and back at the usual "later" time, announced the same way.
        state["offer"] = None
        resp = _leave_offered(user, offer, said_in)
    elif action == "cancel_pending":
        state["pending"], state["choices"], state["offer"] = None, None, None
        resp = _resp(show or "Okay, cancelled.", speak, lang, listen=True, action=action)
    elif action == "end":
        state = {**EMPTY, "history": []}
        resp = _resp(show, speak, lang, listen=False, action="end")
    elif action == "dismiss":
        resp = _resp(show or "Done.", speak, lang, listen=True, action="dismiss")
    elif action == "screen":
        # Downloading, sharing or opening something needs the screen: this voice-only conversation has none.
        resp = _resp(f"{address}, please open JARVIS for that. With the app closed I can only talk.",
                     *_twin(said_in, f"{address_hi}, उसके लिए JARVIS खोलिए। ऐप बंद हो तो मैं सिर्फ़ बात कर सकता हूँ।"),
                     listen=True, action="answer")
    elif action == "ask":
        reader = "the Managing Director" if user.is_md else f"{user.spoken_name}, {services.role_label(user)},"
        ans = ai_brain.answer(draft["ask_text"], state["history"], user=user, address=address, reader=reader, lang=said_in)
        resp = _resp(ans["text"], ans["speak_text"], ans["speak_lang"], listen=True, action="answer")
    elif action == "briefing":
        facts, fallback = services.briefing_facts(user, "now")
        txt, _engine = ai_brain.briefing(facts, fallback, user=user)
        resp = _resp(txt, txt, "hi" if lang_mod.DEVANAGARI.search(txt) else "en", listen=True, action="briefing")
    elif action == "set_setting" and not draft["needs_clarification"]:
        try:
            services.set_prefs(user, draft.get("setting_patch") or {})
            resp = _resp(show, speak, lang, listen=True, action="setting_applied")
        except ServiceError as err:
            resp = _resp(f"{address}, {err.message}", listen=True, action="error")
    elif draft["needs_clarification"] or action == "choose_destination":
        state["pending"] = _slim(draft) if (action in CONFIRMABLE or action == "choose_destination") else None
        state["choices"] = _choices_for(draft)
        resp = _resp(show, speak, lang, listen=True, action=action)
    elif action in CONFIRMABLE:
        state["pending"], state["choices"] = _slim(draft), None
        resp = _resp(show, speak, lang, listen=True, action=action)
    elif draft.get("booked") or draft.get("reminder_saved"):
        if draft.get("card_done"):
            state["pending"], state["choices"] = None, None  # the server settled the waiting card itself
        resp = _resp(show, speak, lang, listen=True, action="saved")
    elif draft.get("card_done") and (pending or choices):
        state["pending"], state["choices"] = None, None  # the waiting card was dropped on the server ("nahi" to a clash)
        resp = _resp(show, speak, lang, listen=True, action="cancel_pending")
    else:
        resp = _resp(show, speak, lang, listen=True, action=action)  # an answer, small talk; a waiting card stays

    # One read, its question answered: the next of the offered ones is announced the same way (count, never the
    # item), so he decides again.
    left = state.get("offer")
    if asked and action in {"confirm_pending", "cancel_pending", "snooze"} and left and left.get("closed_app") and left.get("items"):
        hindi = resp.get("say_lang") == "hi" or said_in == "hi"
        more, more_hi = _more_line(len(left["items"]), address, address_hi)
        resp = {**resp, "show": f"{resp['show']} {more}".strip(), "say": f"{resp['say']} {more_hi if hindi else more}".strip(),
                "say_lang": "hi" if hindi else resp.get("say_lang", "en"), "listen": True}
    state["history"].append({"role": "jarvis", "text": resp["show"]})
    state["history"] = state["history"][-MAX_HISTORY:]
    _save(user, state)
    return resp


OFFER_YES = {"haan", "han", "ha", "haanji", "hanji", "ji", "yes", "yeah", "ok", "okay", "sure", "batao", "bataiye", "bata", "do",
             "bolo", "boliye", "sunao", "sunaiye", "suna", "padho", "padhiye", "padh", "theek", "thik", "hai", "sir", "please",
             "हाँ", "हां", "जी", "बताओ", "बताइए", "बता", "दो", "बोलो", "बोलिए", "सुनाओ", "सुनाइए", "सुना", "पढ़ो", "पढ़िए", "ठीक", "है", "सर"}
OFFER_NO = {"nahi", "nahin", "nhi", "na", "no", "nope", "not", "now", "abhi", "baad", "mein", "me", "rehne", "rahne", "do",
            "chhodo", "chhod", "chodo", "mat", "ji", "sir", "later", "नहीं", "नही", "ना", "बाद", "में", "रहने", "दो", "छोड़ो", "अभी", "मत", "जी", "सर"}


def offer_answer(text: str) -> str | None:
    """"yes" / "no" to "Sir, ek reminder hai. Kya main bataun?" in a few plain words ("batao batao", "haan ji", "nahi
    abhi nahi", "baad mein"); None for anything else (a sentence of its own)."""
    words = [w for w in re.sub(r"[.,!?।]", " ", (text or "").lower()).split() if w]
    if not words or len(words) > 5:
        return None
    if all(w in OFFER_NO for w in words) and any(w not in {"ji", "sir", "do"} for w in words):
        return "no"
    if all(w in OFFER_YES for w in words) and any(w not in {"ji", "sir", "do", "hai"} for w in words):
        return "yes"
    return None


def _more_line(n: int, address: str, address_hi: str) -> tuple[str, str]:
    """"Sir, 2 more. Shall I tell you?" and its Hindi twin: the next of the offered ones, counted, never read unasked."""
    en = f"{address}, {n} more. Shall I tell you?" if n > 1 else f"{address}, one more. Shall I tell you?"
    hi = f"{address_hi}, {n} और हैं। क्या मैं बताऊँ?" if n > 1 else f"{address_hi}, एक और है। क्या मैं बताऊँ?"
    return en, hi


def _drop_address(line: str, address: str, address_hi: str) -> str:
    """"Sir, pay the vendor." -> "Pay the vendor.": the second and later lines of one read-out, so the name is said once."""
    for a in (address, address_hi):
        if a and line.startswith(f"{a}, "):
            rest = line[len(a) + 2:]
            return rest[:1].upper() + rest[1:]
    return line


def _read_offered(state: dict, offer: dict, lang: str, address: str, address_hi: str, upto: int | None = None) -> dict:
    """"Haan" to the count: everything offered is read in one go (his word, 15 Dec 2026: "give all at once, don't give
    in sequence, 'Sir ek reminder hai' again and again"); "those first" (read_some) reads the [upto] chosen ones and
    counts the rest. If one of those read has a question, it is asked at the end (and becomes the thing asked about);
    with several questions none is asked: he answers any of them in his own words."""
    items = list(offer.get("items") or [])
    if not items:
        state["offer"] = None
        return _resp(f"{address}, nothing is waiting.", *_twin(lang, f"{address_hi}, कुछ भी बाकी नहीं है।"), listen=True, action="answer")
    take = len(items) if upto is None else max(1, min(upto, len(items)))
    now, rest = items[:take], items[take:]
    state["offer"] = {**offer, "items": rest} if rest else None
    hindi = bool(lang_mod.DEVANAGARI.search(now[0].get("spoken") or ""))
    lines = [str(i.get("spoken") or i.get("title") or "").strip() for i in now]
    line = " ".join(l if k == 0 else _drop_address(l, address, address_hi) for k, l in enumerate(lines) if l)
    asks = [i for i in now if isinstance(i.get("question"), dict) and i["question"]]
    if len(asks) == 1:
        first, q = asks[0], asks[0]["question"]
        question = q.get("hi") if hindi else q.get("en")
        line = f"{line} {question or ''}".strip()
        state["asked"] = {"kind": first.get("kind") or "reminder", "key": first.get("key") or "", "id": first.get("id") or "",
                          "title": first.get("title") or "", "question": q.get("en") or ""}
        return _resp(line, line, "hi" if hindi else "en", listen=True, action="asking")
    if rest:
        more, more_hi = _more_line(len(rest), address, address_hi)
        line = f"{line} {more_hi if hindi else more}"
        return _resp(line, line, "hi" if hindi else "en", listen=True, action="asking")
    return _resp(line, line, "hi" if hindi else "en", listen=True, action="read_missed")


def _leave_offered(user: User, offer: dict, lang: str, until: datetime | None = None) -> dict:
    """"Nahi" to the count: the offered reminders and alerts come back at the person's usual "later" time (or the
    time he said)."""
    minutes = int(services.get_prefs(user).get("snoozeMinutes") or 15)
    if until is not None and until > timezone.now():
        minutes = max(1, int((until - timezone.now()).total_seconds() // 60))
    until = timezone.now() + timedelta(minutes=minutes)
    for i in offer.get("items") or []:
        try:
            if i.get("key"):
                services.snooze_reminder(user, i["key"].split(":s")[0], until)
            elif i.get("id"):
                services.snooze_alert(user, i["id"], until)
        except (ObjectDoesNotExist, ServiceError, ValueError):
            continue
    label = tu.minutes_phrase(minutes)
    label_hi = tu.minutes_phrase_hi(minutes)
    return _resp(f"Okay, I'll bring it up again in {label}.", *_twin(lang, f"ठीक है, {label_hi} बाद फिर बताऊँगा।"), listen=True, action="snoozed")


OFFER_MISSED_ON_WAKE = False  # he asked for "Hey JARVIS" to be listen-only: no reminders, no offers


def _wake(user: User, state: dict, address: str, private_ok: bool) -> dict:
    """"Hey JARVIS": greet and listen. (Offering missed reminders here is switched off on request.)"""
    now = timezone.now()
    missed = ([r for r in reminders_for(user, hours=1)["reminders"] if datetime.fromisoformat(r["fire_at"]) <= now]
              if OFFER_MISSED_ON_WAKE else [])
    greet_show = f"Ji {address}?"
    greet_hi = f"जी {services.address_hi_of(user)}?" if user.is_md else "जी?"
    if not missed:
        resp = _resp(greet_show, greet_hi, "hi", listen=True, action="greet")
    else:
        items = [{"title": r["title"],
                  "spoken": r["spoken"] if (private_ok or not r["is_private"]) else f"{address}, you have a private reminder."}
                 for r in missed[:10]]
        n = len(missed)
        question = f"While you were away: {n} reminder{'s' if n > 1 else ''}. Shall I read them?"
        state["offer"] = {"question": question, "items": items}
        resp = _resp(f"{greet_show} {question}", f"{greet_hi} जब आप दूर थे: {n} रिमाइंडर। पढ़ कर सुनाऊँ?", "hi",
                     listen=True, action="offer")
    state["history"].append({"role": "jarvis", "text": resp["show"]})
    state["history"] = state["history"][-MAX_HISTORY:]
    _save(user, state)
    return resp


# ------------------------------------------------------------------ doing the work
def _with_overrides(p: dict, over: dict) -> dict:
    """The waiting card with the day / time he settled on ("haan" to the offered slot, or "6 baje")."""
    if not over:
        return p
    p = dict(p)
    if p.get("action") == "change_task":
        p["changes"] = {**(p.get("changes") or {}), **over}
    else:
        p.update(over)
        p["due_label"] = assistant._due_label(p.get("due_date", ""), p.get("due_time", ""))
    p["done_reply"] = ""  # the AI's line named the old time
    return p


def _task_data(p: dict) -> dict:
    return {
        "title": (p.get("title") or "").strip(),
        "notes": p.get("notes") or "",
        "kind": p.get("kind") or "TASK",
        "priority": p.get("priority") or "NORMAL",
        "due_date": date.fromisoformat(p["due_date"]) if p.get("due_date") else None,
        "due_time": time.fromisoformat(p["due_time"]) if p.get("due_time") else None,
        "due_at": datetime.fromisoformat(p["due_at"]) if p.get("due_at") else None,  # "in 5 minutes": exact
        "duration_minutes": p.get("duration_minutes") or None,
        "remind_before_minutes": p.get("remind_before_minutes") or None,
        "announcement": p.get("announcement") or "",
    }


# ------------------------------------------------------------------ answering what the background part asked
def _free_answer(user: User, asked: dict, text: str) -> dict | None:
    """The words after a question that takes free words (see core/promises.py): None when the question is not one of
    those; {"handled": False} when the words were about something else (then they are a sentence of their own)."""
    from . import promises  # local import: promises imports the AI client

    try:
        alert = Alert.objects.filter(id=asked.get("id"), recipient=user).first()
    except (ValueError, ValidationError):
        return None
    q = services.alert_question(alert) if alert else None
    if not q or q.get("kind") not in promises.FREE_KINDS:
        return None
    return promises.answer(user, alert, text)


_WHICH_ONES = re.compile(r"\b(kaun|kaunse|kaun se|konse|kon se|which|which ones?|dikhao|dikha do|show|batao|bata do)\b|कौन|दिखाओ|बताओ",
                         re.IGNORECASE)


def _place_titles(user: User, alert_id: str) -> list[str]:
    """The items a free-time suggestion would place (its plan), when that alert is his and still open."""
    alert = Alert.objects.filter(id=alert_id, recipient=user).first()
    q = alert.question if alert is not None and isinstance(alert.question, dict) else {}
    if q.get("kind") != "place":
        return []
    return [str(p.get("title") or "") for p in (q.get("plan") or []) if isinstance(p, dict) and p.get("title")]


def _task_ref_from_key(key: str, user: User) -> dict | None:
    """A reminder key ("private:<id>:t1700000000:due") -> the task it is about, with its current version. A personal
    item only when it is the speaker's own (the key comes from the phone)."""
    parts = (key or "").split(":")
    if len(parts) < 2 or parts[0] not in ("private", "shared"):
        return None
    if parts[0] == "private":
        task = PrivateTask.objects.filter(id=parts[1], owner=user).first()
    else:
        task = SharedTask.objects.filter(id=parts[1]).first()
    return {"scope": parts[0], "id": str(task.id), "version": task.version, "title": task.title} if task else None


def _snooze(user: User, asked: dict | None, until: datetime, show: str, speak: str, lang: str, said_in: str,
            address: str, address_hi: str) -> dict:
    """"Later": the thing that was just asked about, else whatever JARVIS said last, comes back at `until`."""
    try:
        if asked and asked.get("kind") == "reminder" and asked.get("key"):
            services.snooze_reminder(user, asked["key"], until)
        elif asked and asked.get("kind") == "alert" and asked.get("id"):
            services.snooze_alert(user, asked["id"], until)
        elif services.snooze_last_told(user, until) is None:
            return _resp(f"{address}, I'm not sure which reminder you mean. Say its name and I'll set it.",
                         *_twin(said_in, f"{address_hi}, समझ नहीं आया कौन सा रिमाइंडर। उसका नाम बोलिए, मैं रख दूँगा।"),
                         listen=True, action="answer")
    except (ObjectDoesNotExist, ValueError):
        return _resp(f"Sorry {address}, I couldn't find that any more.",
                     *_twin(said_in, f"माफ़ कीजिए {address_hi}, वो अब नहीं मिला।"), listen=True, action="error")
    return _resp(show, speak, lang, listen=True, action="snoozed")


def _answer_asked(user: User, asked: dict, yes: bool, address: str, address_hi: str, lang: str) -> dict:
    """His yes or no to the question the background part asked after a reminder or an alert."""
    kind, title = asked.get("kind"), asked.get("title", "")
    sir, sir_hi = services.md_address(), services.md_address_hi()
    try:
        if kind == "reminder":
            key = asked.get("key", "")
            if not yes:
                ReminderAck.objects.get_or_create(user=user, key=key)  # leave it: it goes quiet, stays on the list
                return _resp("Okay, leaving it.", *_twin(lang, "ठीक है, रहने देता हूँ।"), listen=True, action="answer")
            ref = _task_ref_from_key(key, user)
            if ref is None:
                raise ObjectDoesNotExist
            to_sir = _complete_one(user, ref)
            ReminderAck.objects.get_or_create(user=user, key=key)
            if to_sir:
                return _resp(f"Sent to {sir} to confirm.", *_twin(lang, f"{sir_hi} को कन्फ़र्म करने के लिए भेज दिया।"),
                             listen=True, action="saved")
            return _resp("Marked as done.", *_twin(lang, "पूरा हुआ मार्क कर दिया।"), listen=True, action="saved")
        alert = Alert.objects.get(id=asked.get("id"), recipient=user)
        q = services.alert_question(alert) or {}
        if q.get("kind") == "accept" and alert.ref_id:
            if yes:
                services.accept_request(user, alert.ref_id)
                line = ("Accepted. It's on your list.", "मंज़ूर कर दिया। आपकी लिस्ट में आ गया।")
            else:
                services.decline_request(user, alert.ref_id)
                line = ("Declined.", "मना कर दिया।")
        elif q.get("kind") == "move" and yes and isinstance(q.get("target"), dict):
            t = q["target"]
            _change_one(user, {"scope": t.get("scope"), "id": t.get("id"), "version": t.get("version") or 1},
                        {"due_date": q.get("to") or (tu.today_local() + timedelta(days=1)).isoformat()}, "Moved from the morning briefing")
            line = (f"Moved {t.get('title', title)} to tomorrow.", f"{t.get('title', title)} कल पर ले गया।")
        elif q.get("kind") == "seen" and yes:
            told = services.mark_seen(user, alert, tell=True)
            to, to_hi = services.giver_words(told.recipient) if told else (sir, sir_hi)
            line = (f"Told {to}.", f"{to_hi} को बता दिया।")
        elif q.get("kind") == "place":
            # "You're free till 4; shall I put these in?": yes lays the planned items into the stretch, no leaves the day.
            line = services.answer_place(user, alert, yes, ack=False)
        else:
            line = ("Okay.", "ठीक है।")
        if alert.ring and alert.seen_at is None:
            services.mark_seen(user, alert, tell=False)  # answered: it was seen ("no" = nobody is told)
        if not alert.acknowledged_at:
            alert.acknowledged_at = timezone.now()
            alert.save(update_fields=["acknowledged_at"])
        return _resp(line[0], *_twin(lang, line[1]), listen=True, action="saved")
    except ServiceError as err:
        return _resp(f"Sorry {address}, {err.message}", *_twin(lang, f"माफ़ कीजिए {address_hi}, {err.message}"), listen=True, action="error")
    except ObjectDoesNotExist:
        return _resp(f"Sorry {address}, I couldn't find that any more.",
                     *_twin(lang, f"माफ़ कीजिए {address_hi}, वो अब नहीं मिला।"), listen=True, action="error")


def _complete_one(user: User, t: dict) -> bool:
    """Returns True when the completion went to Sir for approval instead of being applied."""
    version = int(t.get("version") or 1)
    if t.get("scope") == "private":
        services.update_private_task(user, t["id"], {"status": Status.COMPLETED}, version)
        return False
    _task, request = services.complete_shared_task(user, t["id"], version)
    return request is not None


def _change_one(user: User, t: dict, changes: dict, reason: str) -> bool:
    """Apply a change (or a cancel) to one task. Returns True when it went to Sir for approval instead."""
    version = int(t.get("version") or 1)
    clean = dict(changes)
    if clean.get("due_date"):
        clean["due_date"] = date.fromisoformat(clean["due_date"])
    if clean.get("due_time"):
        clean["due_time"] = time.fromisoformat(clean["due_time"])
    if t.get("scope") == "private":
        services.update_private_task(user, t["id"], clean, version)
        return False
    _task, request = services.change_shared_task(user, t["id"], clean, version, reason)
    return request is not None


def _execute(user: User, p: dict, address: str, lang: str = "en") -> dict:
    """Do what the card says. lang: the language of the "yes" just spoken; the confirmation follows it.
    A card with further items (two meetings in one breath) saves each of them in turn and reports on all."""
    batch = [b for b in (p.get("batch") or []) if isinstance(b, dict)]
    if not batch:
        return _execute_one(user, p, address, lang)
    shared = {"private_task", "md_request", "message"} | actions.PERSON_ACTIONS | set(actions.LEGACY)
    if all(item.get("action") in shared for item in [p] + batch):
        # Many instructions to many people in one go: done together, so one "undo" takes all of them back.
        r = actions.run_card(user, p)
        return _resp(r["en"], *_twin(lang, r["hi"]), listen=True, action="saved" if r["saved"] else "error")
    saved, failed = [], []
    for item in [p] + batch:
        resp = _execute_one(user, item, address, lang)
        (saved if resp["action"] == "saved" else failed).append((item, resp))
    n, k = len(saved), len(failed)
    if not failed:
        spoken = f"Saved all {n}."
        hi = f"सभी {n} सेव हो गए।"
    else:
        names = "; ".join(f"{i.get('title') or 'one item'} ({r['show'].split(': ', 1)[-1].rstrip('.')})" for i, r in failed)
        spoken = f"Saved {n} of {n + k}. Could not save: {names}."
        hi = f"{n + k} में से {n} सेव हुए। ये नहीं हो पाए: {names}।"
    return _resp(spoken, *_twin(lang, hi), listen=True, action="saved" if saved else "error")


def _execute_one(user: User, p: dict, address: str, lang: str = "en") -> dict:
    a = p.get("action")
    targets = p.get("targets") or ([p["target"]] if p.get("target") else [])
    sir, sir_hi = services.md_address(), services.md_address_hi()
    address_hi = services.address_hi_of(user)
    hi = ""
    try:
        if a in TASK_ACTIONS and not (p.get("title") or "").strip():
            raise ServiceError("invalid", "the task has no title.", 422)
        data = _task_data(p) if a in TASK_ACTIONS else {}
        if a in {"private_task", "md_request", "message"} | actions.PERSON_ACTIONS | set(actions.LEGACY):
            # Everything that goes on somebody's list or to somebody (the team's work, a message, the speaker's own):
            # done by the one shared path, which the app's save and JARVIS's own saving use as well.
            r = actions.run_item(user, p)
            actions.remember_done(user, r["undo"], p.get("title") or "")
            spoken, hi = r["en"], r["hi"]
        elif a == "delegation":
            staff = services.staff_qs().get(id=(p.get("staff") or {})["id"])
            task, command = services.delegate_to_staff(user, data, staff, category_key=p.get("category_key") or "",
                                                       description=p.get("transcript", ""))
            if command.state == IntegrationCommand.State.REJECTED:
                task.delete()
                raise ServiceError(command.error_code or "rejected",
                                   command.error_message or "the staff app did not accept it.", 422)
            if command.state == IntegrationCommand.State.SUCCEEDED:
                spoken = f"{staff.name} has the task now. I'll keep track of it."
                hi = f"{staff.name} के पास टास्क पहुँच गया। मैं नज़र रखूँगा।"
            else:
                spoken = f"{address}, sent to {staff.name}. I'm waiting for the staff app to confirm and will tell you."
                hi = f"{address_hi}, {staff.name} को भेज दिया। स्टाफ़ ऐप के कन्फ़र्म करने का इंतज़ार है, बता दूँगा।"
        elif a == "team_delegation":
            ids = [m["id"] for m in (p.get("team") or {}).get("members", [])]
            r = services.delegate_to_team(user, data, ids, category_key=p.get("category_key") or "",
                                          description=p.get("transcript", ""))
            n = len(r["assigned"])
            spoken = f"Given to {n} {'person' if n == 1 else 'people'}."
            hi = f"{n} लोगों को दे दिया।"
            if r["pending"]:
                spoken += f" {len(r['pending'])} still being confirmed."
                hi += f" {len(r['pending'])} अभी कन्फ़र्म होने बाकी हैं।"
            if r["not_assigned"]:
                names = ", ".join(x["name"] for x in r["not_assigned"])
                spoken += f" Could not give it to: {names}."
                hi += f" इन्हें नहीं दे पाया: {names}।"
        elif a in {"accept_request", "decline_request"}:
            if not targets:
                raise ServiceError("invalid", "I don't know which request.", 422)
            for t in targets:
                if a == "accept_request":
                    services.accept_request(user, t["id"])
                else:
                    services.decline_request(user, t["id"])
            verb = "Accepted" if a == "accept_request" else "Declined"
            verb_hi = "मंज़ूर कर" if a == "accept_request" else "मना कर"
            if len(targets) == 1:
                spoken = f"{verb}." + (" It's on your list." if a == "accept_request" else "")
                hi = f"{verb_hi} दिया।" + (" आपकी लिस्ट में आ गया।" if a == "accept_request" else "")
            else:
                spoken = f"{verb} all {len(targets)}."
                hi = f"सभी {len(targets)} {verb_hi} दिए।"
        elif a == "complete":
            if not targets:
                raise ServiceError("invalid", "I don't know which task.", 422)
            to_sir = sum(1 for t in targets if _complete_one(user, t))
            if len(targets) == 1:
                spoken = f"Sent to {sir} to confirm." if to_sir else "Marked as done."
                hi = (f"{sir_hi} को कन्फ़र्म करने के लिए भेज दिया।" if to_sir
                      else "पूरा हुआ मार्क कर दिया।")
            else:
                spoken = f"Marked {len(targets)} as done." + (f" {to_sir} sent to {sir} to confirm." if to_sir else "")
                hi = f"{len(targets)} पूरे हुए मार्क कर दिए।" + (f" {to_sir} {sir_hi} को कन्फ़र्म करने भेजे।" if to_sir else "")
        elif a == "remember":
            services.add_memory(user, p.get("memory_text", ""))
            spoken = "I'll remember that."
            hi = "याद रखूँगा।"
        elif a in {"change_task", "delete_task"}:
            if not targets:
                raise ServiceError("invalid", "I don't know which task.", 422)
            if a == "change_task":
                changes = p.get("changes") or {}
                if not changes:
                    raise ServiceError("invalid", "nothing to change.", 422)
                reason = "Changed by voice: " + assistant.describe_changes(changes)
            else:
                changes, reason = {"status": Status.CANCELLED}, "Cancelled by voice"
            to_sir = sum(1 for t in targets if _change_one(user, t, changes, reason))
            what = "Changed" if a == "change_task" else "Deleted"
            what_hi = "बदल" if a == "change_task" else "हटा"
            if to_sir:
                spoken = f"Sent to {sir} to confirm."
                hi = f"{sir_hi} को कन्फ़र्म करने के लिए भेज दिया।"
            elif len(targets) == 1:
                spoken = f"{what}." + (" It's cancelled, not erased." if a == "delete_task" else "")
                hi = f"{what_hi} दिया।" + (" कैंसल हुआ है, मिटा नहीं।" if a == "delete_task" else "")
            else:
                spoken = f"{what} {len(targets)}."
                hi = f"{len(targets)} {what_hi} दिए।"
        else:
            raise ServiceError("invalid", "I can't do that from here.", 422)
    except ServiceError as err:
        return _resp(f"Sorry {address}, it was not saved: {err.message}",
                     *_twin(lang, f"माफ़ कीजिए {address_hi}, सेव नहीं हुआ: {err.message}"), listen=True, action="error")
    except ObjectDoesNotExist:
        return _resp(f"Sorry {address}, I couldn't find that any more.",
                     *_twin(lang, f"माफ़ कीजिए {address_hi}, वो अब नहीं मिला।"), listen=True, action="error")
    except Exception:  # noqa: BLE001 — a background voice loop must always get an answer
        log.exception("background execute failed")
        return _resp(f"Sorry {address}, something went wrong and it was not saved.",
                     *_twin(lang, f"माफ़ कीजिए {address_hi}, कुछ गड़बड़ हो गई और सेव नहीं हुआ।"), listen=True, action="error")

    if p.get("done_reply") and a in AI_DONE_OK:
        return _resp(p["done_reply"], p.get("done_speak") or p["done_reply"], p.get("done_lang", "en"),
                     listen=True, action="saved")
    return _resp(spoken, *_twin(lang, hi), listen=True, action="saved")
