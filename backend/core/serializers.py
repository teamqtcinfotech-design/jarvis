from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import Kind, Priority, Status

TIME_FORMATS = ["%H:%M", "%H:%M:%S"]


def login_user(user, request) -> dict:
    """The profile that comes with a sign-in (by phone or by password)."""
    from . import services  # noqa: PLC0415  (how this person is addressed comes with the login)
    from .sessions import phone_label  # noqa: PLC0415
    from .views import walkie_url  # noqa: PLC0415  (views import this module; resolved at call time)

    return {"username": user.username, "role": user.role, "name": user.spoken_name,
            "address": services.address_of(user), "address_hi": services.address_hi_of(user),
            "phone": phone_label(user.phone) if user.phone else "",
            "walkie_url": walkie_url(request) if request is not None else ""}


class LoginSerializer(TokenObtainPairSerializer):
    """Sign in by username and password: kept for the phones that still run the old sign-in screen and for the
    console; switched off with JARVIS_PASSWORD_LOGIN=false once everyone signs in by phone. Starts a session."""

    def validate(self, attrs):
        from . import sessions  # noqa: PLC0415
        from rest_framework.exceptions import AuthenticationFailed  # noqa: PLC0415

        if not sessions.password_login_allowed():
            raise AuthenticationFailed({"code": "phone_only", "message": "Please sign in with your phone number."}, code="phone_only")
        super().validate(attrs)
        user = self.user
        request = self.context.get("request")
        body = request.data if request is not None and isinstance(request.data, dict) else {}
        session = sessions.start_session(user, request, name=str(body.get("device_name") or ""),
                                         device_id=str(body.get("device_id") or ""), how="password")
        sessions.notify_new_sign_in(user, session)
        data = sessions.tokens_for(session)
        data["user"] = login_user(user, request)
        return data


class StepsField(serializers.ListField):
    """A checklist: up to 40 steps, each "text" or {"text", "done"}."""
    child = serializers.JSONField()

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 40)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        items = super().to_internal_value(data)
        out = []
        for s in items:
            if isinstance(s, str):
                s = {"text": s}  # no "done": a plain text keeps the tick it already has (services.set_steps)
            if not isinstance(s, dict) or not str(s.get("text") or "").strip():
                raise serializers.ValidationError("Each step needs its text.")
            clean = {"text": str(s["text"]).strip()[:200]}
            if "done" in s:
                clean["done"] = bool(s.get("done"))
            out.append(clean)
        return out


class AmountField(serializers.Field):
    """Rupees as a number or as said ("1.5 lakh", "50,000"); None when empty."""

    def to_internal_value(self, data):
        from .services import clean_amount
        if data in (None, ""):
            return None
        amount = clean_amount(data)
        if amount is None:
            raise serializers.ValidationError("Enter an amount in rupees.")
        return amount

    def to_representation(self, value):
        return float(value) if value is not None else None


class TaskInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, trim_whitespace=True)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    kind = serializers.ChoiceField(choices=Kind.choices, default=Kind.TASK)
    priority = serializers.ChoiceField(choices=Priority.choices, default=Priority.NORMAL)
    due_date = serializers.DateField(required=False, allow_null=True, default=None)
    due_time = serializers.TimeField(required=False, allow_null=True, default=None, input_formats=TIME_FORMATS)
    duration_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=5, max_value=1440,
                                                default=None)
    remind_before_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=1440,
                                                     default=None)
    announcement = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    # "In 5 minutes": the exact moment, seconds included (then due_date / due_time are not needed).
    due_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    # Nov 2026: a repeat rule ("daily", "weekly:0,2", "monthly:10", "yearly:03-31"), when it ends, the checklist,
    # and the amount of an approval or a payment (rupees).
    repeat = serializers.CharField(max_length=40, required=False, allow_blank=True)
    repeat_until = serializers.DateField(required=False, allow_null=True)
    steps = StepsField(required=False)
    amount = AmountField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs.get("due_time") and not attrs.get("due_date") and not attrs.get("due_at"):
            raise serializers.ValidationError({"due_date": "A date is required when a time is given."})
        return attrs


class DelegationInputSerializer(TaskInputSerializer):
    staff_id = serializers.IntegerField()
    category_key = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    # The full spoken instruction; TaskPanel keeps it as the task description (guide §3 step 3).
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True, default="")


class PaTaskInputSerializer(TaskInputSerializer):
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True, default="")
    meeting_with_pa = serializers.BooleanField(required=False, default=False)


class TeamDelegationSerializer(TaskInputSerializer):
    staff_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=60)
    category_key = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True, default="")


class PaTaskStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[(s, s) for s in (Status.OPEN, Status.IN_PROGRESS, Status.BLOCKED,
                                                                Status.COMPLETED)])
    expected_version = serializers.IntegerField(min_value=1)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class RequestInputSerializer(TaskInputSerializer):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class TaskPatchSerializer(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)
    title = serializers.CharField(max_length=200, required=False)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    priority = serializers.ChoiceField(choices=Priority.choices, required=False)
    kind = serializers.ChoiceField(choices=Kind.choices, required=False)
    status = serializers.ChoiceField(
        choices=[(s, s) for s in (Status.OPEN, Status.IN_PROGRESS, Status.BLOCKED, Status.CANCELLED)], required=False
    )
    due_date = serializers.DateField(required=False, allow_null=True)
    due_time = serializers.TimeField(required=False, allow_null=True, input_formats=TIME_FORMATS)
    duration_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=5, max_value=1440)
    remind_before_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=1440)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    repeat = serializers.CharField(max_length=40, required=False, allow_blank=True)
    repeat_until = serializers.DateField(required=False, allow_null=True)
    amount = AmountField(required=False, allow_null=True)

    def changes(self) -> dict:
        data = dict(self.validated_data)
        data.pop("expected_version", None)
        data.pop("reason", None)
        return data


class VersionSerializer(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)


class StepsPatchSerializer(serializers.Serializer):
    """The checklist: the whole list (steps), or one step ticked (index + done)."""
    steps = StepsField(required=False)
    index = serializers.IntegerField(required=False, min_value=0, max_value=39)
    done = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        if "steps" not in attrs and "index" not in attrs:
            raise serializers.ValidationError("Send the steps, or the index of the step to tick.")
        return attrs


class NoteSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=1000, trim_whitespace=True)


class ApproveSerializer(serializers.Serializer):
    approve = serializers.BooleanField()
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class ConversationTurnSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=[("user", "user"), ("jarvis", "jarvis")])
    text = serializers.CharField(max_length=2000, allow_blank=True, trim_whitespace=True)


class ChoiceItemSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=64)
    title = serializers.CharField(max_length=200, allow_blank=True)


class ChoicesSerializer(serializers.Serializer):
    """JARVIS just asked "which one?" — these are the options; the new text is the answer."""
    intent = serializers.ChoiceField(choices=[(i, i) for i in ("complete_task", "accept_request", "decline_request",
                                                               "change_task", "delete_task")])
    items = ChoiceItemSerializer(many=True, max_length=10)


class InterpretSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=1000, trim_whitespace=True)
    previous = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    # Last turns of the current conversation (kept on the phone only; never stored on the server).
    history = ConversationTurnSerializer(many=True, required=False, default=list)
    # A draft JARVIS has just read back and is waiting to have confirmed (e.g. "Personal task: Call Mehta, tomorrow 11 AM").
    awaiting = serializers.CharField(max_length=400, required=False, allow_blank=True, default="")
    choices = ChoicesSerializer(required=False, allow_null=True, default=None)
    # The waiting card itself, so a "yes" can take the time JARVIS offered, or a new time can be checked again.
    pending = serializers.JSONField(required=False, allow_null=True, default=None)
    # What JARVIS just asked and is waiting on (a count of what came with its items, a reminder's question, the
    # card), so the brain reads the words as its answer (27 Nov 2026).
    asked = serializers.JSONField(required=False, allow_null=True, default=None)
    # The data card on the phone's screen right now (kind, title, first items), so "is list ka PDF" or
    # "pehla wala kholo" can be understood. Only short plain fields are used (see assistant._clean_screen).
    screen = serializers.JSONField(required=False, allow_null=True, default=None)

    def validate_screen(self, value):
        import json
        if value is not None and (not isinstance(value, dict) or len(json.dumps(value, default=str)) > 6000):
            return None  # not worth failing the request over: it is only a hint
        return value

    def validate_history(self, value):
        return value[-8:]

    def validate_pending(self, value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise serializers.ValidationError("pending must be an object.")
        import json
        if len(json.dumps(value, default=str)) > 16000:
            raise serializers.ValidationError("pending is too large.")
        return value


class FocusSerializer(serializers.Serializer):
    """The item the phone just spoke about or opened (core/act.py set_focus): its id, list and title."""
    id = serializers.CharField(max_length=64)
    scope = serializers.ChoiceField(choices=["private", "shared"], required=False, default="shared")
    title = serializers.CharField(max_length=500, required=False, allow_blank=True, default="", trim_whitespace=True)


class WhatsAppSendSerializer(serializers.Serializer):
    """A WhatsApp text from the message sheet: who (a name JARVIS knows, or a number), the words, and when (left out =
    now)."""
    to = serializers.CharField(max_length=120, trim_whitespace=True)
    text = serializers.CharField(max_length=2000, trim_whitespace=True)
    send_at = serializers.DateTimeField(required=False, allow_null=True, default=None)


class LiveToolSerializer(InterpretSerializer):
    """A form the live voice model filled (core/livevoice.py): the tool's name and arguments, with the same
    conversation state the phone sends with a sentence (the waiting card, the choices, the screen)."""
    text = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="", trim_whitespace=True)
    name = serializers.CharField(max_length=40)
    arguments = serializers.JSONField(required=False, default=dict)
    private_ok = serializers.BooleanField(required=False, default=True)
    # The id of the sentence the line committed for this call (one per sentence): the same id again is the same turn.
    utterance_id = serializers.CharField(max_length=80, required=False, allow_blank=True, default="", trim_whitespace=True)

    def validate_arguments(self, value):
        import json
        if isinstance(value, str):
            try:
                value = json.loads(value or "{}")
            except ValueError:
                value = {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("arguments must be an object.")
        if len(json.dumps(value, default=str)) > 12000:
            raise serializers.ValidationError("arguments are too large.")
        return value


class LiveUsageSerializer(serializers.Serializer):
    """How long a live voice line stayed open (billed per minute), when the phone closes it."""
    seconds = serializers.IntegerField(min_value=0, max_value=4 * 3600)


class AboutSerializer(serializers.Serializer):
    """The reminder or alert the phone's background part has just spoken and asked about; the words are the answer.
    Or (26 Nov 2026) the count it said instead ("Sir, ek reminder hai. Kya main bataun?"): kind "offer" with the
    items behind it, so a yes reads them one at a time and a no brings them back later."""
    kind = serializers.ChoiceField(choices=[("reminder", "reminder"), ("alert", "alert"), ("offer", "offer")])
    key = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")   # reminder key
    id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")      # alert id
    title = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    question = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    # offer: the items behind the count [{kind, key, id, title, spoken, question}], at most 20.
    items = serializers.JSONField(required=False, allow_null=True, default=None)

    def validate_items(self, value):
        if value is None:
            return None
        if not isinstance(value, list):
            raise serializers.ValidationError("items must be a list")
        out = []
        for it in value[:20]:
            if not isinstance(it, dict):
                continue
            clean = {k: str(it.get(k) or "")[:600] for k in ("kind", "key", "id", "title", "spoken")}
            clean["question"] = it.get("question") if isinstance(it.get("question"), dict) else None
            out.append(clean)
        return out


class TurnSerializer(serializers.Serializer):
    """One thing the user said to the background listener (or a wake / reset event)."""
    text = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="", trim_whitespace=True)
    event = serializers.ChoiceField(choices=[("", ""), ("wake", "wake"), ("reset", "reset"), ("ask", "ask")],
                                    required=False, default="")
    locked = serializers.BooleanField(required=False, default=False)
    private_ok = serializers.BooleanField(required=False, default=True)
    about = AboutSerializer(required=False, allow_null=True, default=None)


class PhoneLogEventSerializer(serializers.Serializer):
    level = serializers.ChoiceField(choices=[("error", "error"), ("warn", "warn"), ("info", "info")], required=False, default="error")
    where = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    message = serializers.CharField(max_length=500, trim_whitespace=True)
    at = serializers.DateTimeField()


class DiagnosticsSerializer(serializers.Serializer):
    """What went wrong on the phone lately, sent in one go ("send diagnostics", or after a crash)."""
    app_version = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    events = PhoneLogEventSerializer(many=True, max_length=100)


class SnoozeSerializer(serializers.Serializer):
    """"Later" for one reminder (key) or alert (alert_id), or for whatever JARVIS said last (last). Until a moment,
    or in a number of minutes; neither = the person's usual snooze."""
    key = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    alert_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    last = serializers.BooleanField(required=False, default=False)
    until = serializers.DateTimeField(required=False, allow_null=True, default=None)
    minutes = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=1440, default=None)


class AskSerializer(serializers.Serializer):
    question = serializers.CharField(max_length=1000, trim_whitespace=True)
    lang = serializers.ChoiceField(choices=[("en", "en"), ("hi", "hi")], required=False, default="en")
    history = ConversationTurnSerializer(many=True, required=False, default=list)

    def validate_history(self, value):
        return value[-8:]


class MemoryInputSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=300, trim_whitespace=True)


class DecisionSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class AckSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=200)


class ToldSerializer(serializers.Serializer):
    """Things the phone has just spoken or shown once: reminder keys and/or alert ids."""
    keys = serializers.ListField(child=serializers.CharField(max_length=200), required=False, default=list, max_length=100)
    ids = serializers.ListField(child=serializers.CharField(max_length=64), required=False, default=list, max_length=100)
