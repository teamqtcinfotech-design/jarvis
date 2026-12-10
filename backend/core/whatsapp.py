"""WhatsApp texts (28 Nov 2026): "Nikki ko WhatsApp karo ki kal 10 baje aa jaye" sends a text to her phone through the
watipro.in API, at once or at the moment said ("kal subah 9 baje Mansi ko WhatsApp karna ki report bhej de").

The number is JARVIS's own knowledge, never a guess: a team member's sign-in phone (User.phone, set by the MD on the
Team page), a staff member's phone from the panel's directory, a partner's phone from the panel's partners report
(their note, 28 Nov 2026), or a number the speaker says outright. A saved contact holds no number, so for one the
honest answer is "the number is not known". Every message is a row (WhatsAppMessage): sent now, held for its
moment (the worker's send_due sends it), or failed with the API's own words. A slip the API calls temporary (503, the
network) is tried again a minute later, three times in all. A sent message cannot be unsent; a held one can be cancelled.

Off unless configured (WATIPRO_INSTANCE_ID and WATIPRO_ACCESS_TOKEN in .env): the brain is not offered the tool. The
token travels only inside the request; it is never logged, and numbers in the log show only their last four digits.
"""
import json
import logging
import re
import threading
import time
from datetime import timedelta

import requests
from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone

from . import services
from .models import Contact, User, WhatsAppMessage
from .services import ServiceError

log = logging.getLogger("jarvis.whatsapp")

MAX_ATTEMPTS = 3                    # tries for one message before it is marked failed
RETRY_AFTER = timedelta(seconds=60)  # after a slip the API calls temporary, the worker tries again this much later
TEXT_MAX_CHARS = 4000
DUE_BATCH = 20                      # messages one worker pass sends at most (it comes round again in seconds)
SENDER_EVERY_S = 10                 # the server's own sender thread (below) looks for due messages this often


class WhatsAppError(Exception):
    """What the API said no to: its HTTP status and its own words. retryable = worth another try later (the engine
    was unavailable, the network slipped); otherwise the message itself, the token or the plan is the problem."""

    def __init__(self, status: int, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.status, self.message, self.retryable = status, message, retryable


# ------------------------------------------------------------------------------------------------- switched on?
def configured() -> bool:
    return bool(getattr(settings, "WATIPRO_INSTANCE_ID", "") and getattr(settings, "WATIPRO_ACCESS_TOKEN", ""))


def enabled() -> bool:
    return bool(getattr(settings, "JARVIS_WHATSAPP_ENABLED", False) and configured())


# ------------------------------------------------------------------------------------------------- numbers
def normalise_number(text) -> str | None:
    """"98765 43210", "+91 98765 43210", "919876543210" -> "919876543210" (digits with the country code, as the API
    wants it). None for anything that is not an Indian number: 10 digits, or 12 starting with 91."""
    digits = re.sub(r"\D", "", str(text or ""))
    if len(digits) == 10:
        return "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return digits
    return None


def item(row: WhatsAppMessage) -> dict:
    """One message as the phone shows it (the Log screen's sheet, 29 Nov 2026)."""
    return {"id": str(row.id), "to": row.to_name or shown(row.to_number), "number": shown(row.to_number), "text": row.text,
            "status": row.status.lower(), "send_at": row.send_at.isoformat() if row.send_at else None,
            "sent_at": row.sent_at.isoformat() if row.sent_at else None, "created_at": row.created_at.isoformat(), "error": row.error}


def history(user: User, to: str = "", limit: int = 30) -> list[dict]:
    """The last messages this person sent through JARVIS, newest first; `to` narrows to one number or name."""
    qs = WhatsAppMessage.objects.filter(created_by=user)
    if to.strip():
        number = normalise_number(to)
        qs = qs.filter(to_number=number) if number else qs.filter(to_name__icontains=to.strip()[:60])
    return [item(r) for r in qs[:max(1, min(limit, 100))]]


def masked(number: str) -> str:
    """"919876543210" -> "********3210": a number in the log shows only its last four digits."""
    n = str(number or "")
    return "*" * max(0, len(n) - 4) + n[-4:]


def shown(number: str) -> str:
    """"919876543210" -> "+91 98765 43210", the way the Team page shows a number."""
    from .sessions import phone_label  # noqa: PLC0415 — sessions imports services, which this module imports

    return phone_label("+" + str(number or ""))


def number_for(user: User, name: str, *, partners: bool = True) -> tuple[str, str]:
    """The number for a name, from JARVIS's own data: (number as digits, who it is). A number said outright is taken
    as it is ("" for who). A team member (by name or job, as the rest of JARVIS finds people) has the phone they sign
    in with; a staff member of the panel and a saved contact are known people with no number on record ("", who);
    a stranger is ("", ""). Two people fitting the name raise a ServiceError naming the choices. partners=False skips
    the panel's partners report (a network call) for a name nobody here knows (the quick lane, 1 Dec 2026)."""
    said = normalise_number(name)
    if said:
        return said, ""
    found = services.find_people(name)
    if found["status"] in ("known", "close"):
        person = found["people"][0]
        return normalise_number(person.phone) or "", person.spoken_name
    if found["status"] == "ambiguous":
        raise ServiceError("ambiguous", f"which {name}: " + " or ".join(found["options"][:3]) + "?", 422, options=found["options"][:3])
    matches, _partial = services.resolve_staff(name)
    if len(matches) == 1:
        # The panel's directory carries each person's phone (their note, 28 Nov 2026), kept on the StaffMember row.
        return normalise_number(matches[0].phone) or "", f"{matches[0].name} (staff panel)"
    if len(matches) > 1:
        options = [f"{m.name} from {m.department}" if m.department else m.name for m in matches[:3]]
        raise ServiceError("ambiguous", f"which {name}: " + " or ".join(options) + "?", 422, options=options)
    key = services.norm_person(name)
    from . import evidence  # noqa: PLC0415 — evidence builds on the modules this one imports

    for contact in Contact.objects.filter(owner=user)[:services.CONTACT_LIMIT]:
        cn = services.norm_person(contact.name)
        # By the letters, or by how the name sounds in either script (1 Dec 2026: "आकाश" never met the contact "Aakash").
        if key and cn and (cn == key or key in cn.split() or cn in key.split() or cn in key or evidence.names_match(name, contact.name)):
            # A saved contact carries the number he gave for them (29 Nov 2026), or none yet.
            return normalise_number(contact.phone) or "", f"{contact.name} (contact)"
    return partner_number(name) if partners else ("", "")


def partner_number(name: str) -> tuple[str, str]:
    """A partner of the company, looked up in the panel's partners report by name (their note, 28 Nov 2026: the
    report's Phone column carries the full number): (number, "Name (partner)") for exactly one match, ("", "") when
    the panel is not connected, knows nobody by that name, or cannot be reached; two or more fits raise the choice."""
    if settings.TASKPANEL_MODE != "gateway" or len(services.norm_person(name)) < 3:
        return "", ""
    from .taskpanel.client import get_client  # noqa: PLC0415 — the panel client builds on services
    try:
        data = get_client().report("partners", {"query": name, "result_mode": "list", "page": 1})
    except Exception as err:  # noqa: BLE001 — the panel being away only means the number is not known right now
        log.info("partner lookup unavailable (%s)", type(err).__name__)
        return "", ""
    rows = [r for r in (data.get("records") or []) if isinstance(r, dict)]
    if not rows:
        return "", ""

    def field(row: dict, *words: str) -> str:
        for k, v in row.items():
            if any(w in str(k).lower() for w in words) and v not in (None, ""):
                return str(v)
        return ""

    if len(rows) > 1:
        options = [field(r, "name") or field(r, "id") for r in rows[:3]]
        raise ServiceError("ambiguous", f"which {name}: " + " or ".join(o for o in options if o) + "?", 422, options=options)
    who = field(rows[0], "name") or name
    return normalise_number(field(rows[0], "phone", "mobile")) or "", f"{who} (partner)"


# ------------------------------------------------------------------------------------------------- sending
def send_now(to_number: str, text: str, *, user: User, about: str = "") -> WhatsAppMessage:
    """Send a text at once. The row is made first, so nothing that reached the API is ever unrecorded, then the API
    is called and its answer kept on the row: SENT with the API's message id; still QUEUED (the worker tries again in
    a minute) after a slip the API calls temporary; FAILED with the API's own words when it refused the message."""
    row = _row(user, to_number, text, about, send_at=None)
    _attempt(row, timezone.now())
    return row


def schedule(to_number: str, text: str, send_at, *, user: User, about: str = "") -> WhatsAppMessage:
    """Hold a text until `send_at`; send_due sends it then (the worker's, or this server's own sender thread, whichever
    comes first: 3 Dec 2026, a laptop with no worker held every scheduled text for good while the brain said
    "schedule kar diya"). A moment already past means now."""
    if send_at is None or send_at <= timezone.now():
        return send_now(to_number, text, user=user, about=about)
    row = _row(user, to_number, text, about, send_at=send_at)
    log.info("whatsapp to %s held until %s", masked(row.to_number), send_at.isoformat(timespec="minutes"))
    ensure_sender()
    return row


def send_due(now=None) -> int:
    """Every queued message whose moment has come is sent (a row meant for now that is still queued a minute later
    was left mid-send by a crash: it goes too). Called by the worker every few seconds and by this server's own
    sender thread; a row is claimed before it is sent (_attempt), so two callers never send one message twice.
    Returns how many were sent."""
    if not enabled():
        return 0
    now = now or timezone.now()
    due = (WhatsAppMessage.objects.filter(status=WhatsAppMessage.Status.QUEUED)
           .filter(Q(send_at__lte=now) | Q(send_at__isnull=True, created_at__lte=now - RETRY_AFTER))
           .select_related("created_by").order_by("created_at")[:DUE_BATCH])
    sent = 0
    for row in due:
        _attempt(row, now)
        sent += row.status == WhatsAppMessage.Status.SENT
    return sent


# ------------------------------------------------------------------------------------- the server's own sender
# A held text must go at its moment even when the worker process is down or not running at all (the laptop, 3 Dec
# 2026). The first held text starts a daemon thread in this process that runs send_due every SENDER_EVERY_S; the
# worker keeps doing the same, and the claim in _attempt makes the two safe together.
_sender = {"thread": None}
_sender_lock = threading.Lock()


def ensure_sender() -> bool:
    """Start the sender thread once per process (off in tests and where JARVIS_WHATSAPP_SENDER_THREAD says so)."""
    if not getattr(settings, "JARVIS_WHATSAPP_SENDER_THREAD", True):
        return False
    with _sender_lock:
        t = _sender["thread"]
        if t is not None and t.is_alive():
            return True
        t = threading.Thread(target=_sender_loop, name="jarvis-whatsapp-sender", daemon=True)
        _sender["thread"] = t
        t.start()
        log.info("whatsapp: the server's own sender thread is up (every %d s)", SENDER_EVERY_S)
        return True


def _sender_loop() -> None:
    while True:
        time.sleep(SENDER_EVERY_S)
        try:
            went = send_due()
            if went:
                log.info("whatsapp: the server's sender sent %d held message(s)", went)
        except Exception:  # noqa: BLE001 — the loop goes on; the worker is the other sender
            log.exception("whatsapp: the server's sender failed this pass")
        finally:
            close_old_connections()


def cancel(row_id, user: User) -> bool:
    """Take a held message back (undo, "wo WhatsApp mat bhejna"): only one of the speaker's own that has not gone
    yet. A sent message cannot be unsent. True when it was cancelled."""
    row = WhatsAppMessage.objects.filter(id=row_id, created_by=user).first()
    if row is None or row.status != WhatsAppMessage.Status.QUEUED:
        return False
    row.status = WhatsAppMessage.Status.CANCELLED
    row.save(update_fields=["status"])
    services.audit(user, "whatsapp.cancel", "whatsapp", row.id, masked(row.to_number))
    return True


def status() -> dict:
    """The instance's connection status, as the API reports it (manage.py whatsapp_check)."""
    return _request("/get_status", {"instance_id": settings.WATIPRO_INSTANCE_ID, "access_token": settings.WATIPRO_ACCESS_TOKEN})


def _row(user: User, to_number: str, text: str, about: str, send_at) -> WhatsAppMessage:
    number = normalise_number(to_number)
    if not number:
        raise ServiceError("bad_number", "that is not a phone number I can send to.", 422)
    text = str(text or "").strip()[:TEXT_MAX_CHARS]  # the speaker's words as they are: nothing added, nothing reflowed
    if not text:
        raise ServiceError("invalid", "what should the message say?", 422)
    return WhatsAppMessage.objects.create(created_by=user, to_number=number, to_name=" ".join(str(about or "").split())[:120],
                                          text=text, send_at=send_at)


def _attempt(row: WhatsAppMessage, now) -> None:
    """One try at the API for this row, and the row's state after it. The try is claimed first with one atomic
    update (status still queued, attempts still what this caller saw): the worker and the server's sender thread
    may both find the same due row, and only the one whose claim lands sends it."""
    claimed = WhatsAppMessage.objects.filter(id=row.id, status=WhatsAppMessage.Status.QUEUED, attempts=row.attempts).update(attempts=row.attempts + 1)
    if not claimed:
        row.refresh_from_db()
        return  # another sender has it (or it was cancelled meanwhile)
    row.attempts += 1
    try:
        data = _request("/send", {"number": row.to_number, "type": "text", "message": row.text,
                                  "instance_id": settings.WATIPRO_INSTANCE_ID, "access_token": settings.WATIPRO_ACCESS_TOKEN})
    except WhatsAppError as err:
        row.error = err.message[:300]
        if err.retryable and row.attempts < MAX_ATTEMPTS:
            row.send_at = now + RETRY_AFTER
            log.warning("whatsapp to %s slipped (try %d of %d, HTTP %s: %s); again in %ds", masked(row.to_number), row.attempts,
                        MAX_ATTEMPTS, err.status, err.message, RETRY_AFTER.seconds)
        else:
            row.status = WhatsAppMessage.Status.FAILED
            log.warning("whatsapp to %s failed for good after %d tr%s (HTTP %s: %s)", masked(row.to_number), row.attempts,
                        "y" if row.attempts == 1 else "ies", err.status, err.message)
        row.save(update_fields=["attempts", "error", "send_at", "status"])
        return
    row.status, row.sent_at, row.error = WhatsAppMessage.Status.SENT, now, ""
    row.api_message_id = _message_id(data)[:120]
    if not row.api_message_id:
        # The service took the message but named no id (10 Dec 2026: watipro answered with an empty body while its own
        # dashboard showed the text and nothing reached the phone): its reply goes in the log, token blanked, so the
        # next such case is read there; the line said is "handed to WhatsApp", not "sent" (core/act.py _send_whatsapp).
        log.warning("whatsapp to %s: accepted with no message id; the service's reply: %s", masked(row.to_number),
                    json.dumps(scrub(data), ensure_ascii=False, default=str)[:300])
    row.save(update_fields=["attempts", "error", "status", "sent_at", "api_message_id"])
    services.audit(row.created_by, "whatsapp.send", "whatsapp", row.id, masked(row.to_number))
    log.info("whatsapp sent to %s (api id %s)", masked(row.to_number), row.api_message_id or "-")


def scrub(data):
    """The API's reply without anything called a token or a secret, whatever shape it comes in (the log, the check command)."""
    if isinstance(data, dict):
        return {k: ("***" if any(w in str(k).lower() for w in ("token", "secret", "password")) else scrub(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [scrub(v) for v in data]
    return data


def _message_id(data: dict) -> str:
    """The API's id for a sent message, wherever its reply keeps it (the shape is not documented, so the usual places
    are tried); "" when none is found, which still counts as sent."""
    for path in (("message_id",), ("id",), ("message", "key", "id"), ("message", "id"), ("data", "key", "id"), ("data", "message_id"),
                 ("data", "id"), ("key", "id")):
        node = data
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, (str, int)) and not isinstance(node, bool) and str(node).strip():
            return str(node).strip()
    return ""


# ------------------------------------------------------------------------------------------------- the wire
def _request(path: str, params: dict) -> dict:
    """The ONE call to the API (tests replace it): POST {WATIPRO_BASE_URL}{path} with the parameters as a form; the
    JSON body back, or a WhatsAppError carrying the API's status and words. Errors come as {"status": "error",
    "message": ...} with 400 (a bad parameter, the instance not connected), 401 (the token), 403 (the plan or a limit),
    404 (no such instance), 503 (the engine is down for the moment: worth another try). Nothing here is logged: the
    parameters hold the token and the message."""
    url = settings.WATIPRO_BASE_URL.rstrip("/") + "/" + path.lstrip("/")
    try:
        resp = requests.post(url, data=params, headers={"Accept": "application/json", "User-Agent": "jarvis-server/1"},
                             timeout=settings.WATIPRO_TIMEOUT_SECONDS)
    except requests.Timeout as exc:
        raise WhatsAppError(0, "the WhatsApp service did not answer in time", retryable=True) from exc
    except requests.RequestException as exc:
        raise WhatsAppError(0, "the WhatsApp service could not be reached", retryable=True) from exc
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {"result": data}
    if resp.status_code >= 400 or str(data.get("status") or "").lower() == "error":
        status_code = resp.status_code if resp.status_code >= 400 else 400
        message = " ".join(str(data.get("message") or data.get("error") or f"the WhatsApp service returned HTTP {status_code}").split())
        raise WhatsAppError(status_code, message, retryable=status_code == 429 or status_code >= 500)
    return data
