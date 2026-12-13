"""JARVIS data model.

Privacy boundary: ``PrivateTask`` is a separate, encrypted table that only the MD
can reach. PA-facing code paths never return its content; the only PA-visible
derivative is anonymous busy time (start/end, no title).
"""
import json
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q

from .crypto import DeterministicEncryptedTextField, EncryptedTextField


class User(AbstractUser):
    class Role(models.TextChoices):
        MD = "MD", "Managing Director"
        PA = "PA", "Personal Assistant"
        MG = "MG", "Manager"
        TM = "TM", "Team member"  # everyone else on the team (accounts, farm manager, director, ...)

    role = models.CharField(max_length=2, choices=Role.choices, default=Role.PA)
    display_name = models.CharField(max_length=80, blank=True)
    # What the person does ("Accountant", "Farm Manager", "Director"): JARVIS finds people by it ("accountant ko
    # bolo") and says it. The department groups people for messages and work to a team ("accounts team ko bolo").
    job_title = models.CharField(max_length=80, blank=True, default="")
    department = models.CharField(max_length=80, blank=True, default="")
    # "male" / "female" / "" (not said): set by the MD on the Team page, never guessed from a name. Only used for
    # "he / she" and the Hindi verb forms when JARVIS speaks ABOUT the person.
    gender = models.CharField(max_length=6, blank=True, default="")
    # The phone number this person signs in with (an OTP by SMS; Nov 2026), in international form (+91…). Only the
    # MD sets it, on the Team page. Empty = this person cannot sign in by phone yet.
    phone = models.CharField(max_length=20, blank=True, default="", db_index=True)

    class Meta:
        constraints = [
            # This is a private, single-executive app: exactly one MD account can exist.
            models.UniqueConstraint(fields=["role"], condition=Q(role="MD"), name="single_md_account"),
            models.UniqueConstraint(fields=["phone"], condition=~Q(phone=""), name="unique_phone_number"),
        ]

    @property
    def is_md(self) -> bool:
        return self.role == self.Role.MD

    @property
    def is_pa(self) -> bool:
        return self.role == self.Role.PA

    @property
    def is_mg(self) -> bool:
        return self.role == self.Role.MG

    @property
    def is_assistant(self) -> bool:
        """Everyone who is not the MD: the PA, the manager and every other team member. None of them ever sees the
        MD's personal items (or anybody else's)."""
        return self.role != self.Role.MD

    @property
    def sees_md_diary(self) -> bool:
        """The PA and the manager run the MD's diary: they see his OFFICIAL items (never his personal ones) and when
        he is busy. Other team members see only what they gave him or asked him for."""
        return self.role in (self.Role.PA, self.Role.MG)

    @property
    def title_label(self) -> str:
        """The person's job as said aloud: their job title, else the role ("PA", "Manager")."""
        if self.job_title:
            return self.job_title
        return {"MD": "Managing Director", "PA": "PA", "MG": "Manager"}.get(self.role, "Team member")

    @property
    def spoken_name(self) -> str:
        return self.display_name or self.first_name or self.username


class Department(models.Model):
    """A group of people on the team (Accounts, Farm, Social Media…), made and changed by the MD, by voice or on the
    Departments page. Only team members belong to one; the MD, the manager and the PA never do (they work across all
    of them). `User.department` (text) mirrors a person's first department for older screens."""

    name = models.CharField(max_length=80, unique=True)
    name_hi = models.CharField(max_length=80, blank=True, default="")
    aliases = models.JSONField(default=list, blank=True)  # other ways people say it ("accounts team", "hisaab")
    colour = models.CharField(max_length=7, blank=True, default="")
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="departments", blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Section(models.Model):
    """A folder for work (GST, Accounts, Franchise…) shared across the company, or a person's own personal folder
    that nobody else sees. JARVIS files every task into one from the words, and learns each section's words."""

    class Kind(models.TextChoices):
        WORK = "WORK", "Work (shared)"
        PERSONAL = "PERSONAL", "Personal (one person's own)"

    name = models.CharField(max_length=80)
    name_hi = models.CharField(max_length=80, blank=True, default="")
    aliases = models.JSONField(default=list, blank=True)  # words that file a task here, learned and given
    colour = models.CharField(max_length=7, blank=True, default="")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.WORK)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="personal_sections")
    # The department this section belongs with (Accounts ↔ Accounts): its members' own work files here by default.
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="sections")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["name", "kind", "owner"], name="unique_section_name")]

    def __str__(self):
        return self.name


class Priority(models.TextChoices):
    URGENT = "URGENT", "Urgent"
    HIGH = "HIGH", "High"
    NORMAL = "NORMAL", "Normal"
    LOW = "LOW", "Low"


PRIORITY_RANK = {"URGENT": 0, "HIGH": 1, "NORMAL": 2, "LOW": 3}


class Status(models.TextChoices):
    OPEN = "OPEN", "Open"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    BLOCKED = "BLOCKED", "Blocked"
    COMPLETED = "COMPLETED", "Completed"
    CANCELLED = "CANCELLED", "Cancelled"


CLOSED_STATUSES = {Status.COMPLETED, Status.CANCELLED}


class Kind(models.TextChoices):
    TASK = "TASK", "Task"
    MEETING = "MEETING", "Meeting"
    CALL = "CALL", "Call"
    PAYMENT = "PAYMENT", "Payment"
    FOLLOW_UP = "FOLLOW_UP", "Follow-up"
    # Nov 2026: something the MD (or whoever it is for) approves or declines, with the amount asked for.
    APPROVAL = "APPROVAL", "Approval"


class DueKind(models.TextChoices):
    NONE = "NONE", "No deadline"
    DATE = "DATE", "Date only"
    TIMED = "TIMED", "Date and time"


class TaskFields(models.Model):
    """Fields shared by private and shared tasks. Deadline and planned slot stay separate."""

    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=11, choices=Status.choices, default=Status.OPEN)
    kind = models.CharField(max_length=9, choices=Kind.choices, default=Kind.TASK)

    due_kind = models.CharField(max_length=5, choices=DueKind.choices, default=DueKind.NONE)
    due_date = models.DateField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    original_due_date = models.DateField(null=True, blank=True)
    original_due_at = models.DateTimeField(null=True, blank=True)

    scheduled_start = models.DateTimeField(null=True, blank=True)
    scheduled_end = models.DateTimeField(null=True, blank=True)
    estimated_minutes = models.PositiveIntegerField(null=True, blank=True)
    remind_before_minutes = models.PositiveIntegerField(null=True, blank=True)

    version = models.PositiveIntegerField(default=1)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Repeats (Nov 2026): "" = once; "daily"; "weekly:0,2" (Monday = 0); "monthly:10" (the 10th; "last" = month end);
    # "yearly:MM-DD". The next copy is made by core/recurrence.py once this one is closed or its time has passed;
    # repeat_until (inclusive) ends the series.
    repeat = models.CharField(max_length=40, blank=True, default="")
    repeat_until = models.DateField(null=True, blank=True)
    # An approval (Kind.APPROVAL) carries the amount asked for, in rupees; other kinds leave it empty.
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    # The checklist inside the task ("Pune trip: hotel, flights, car"): JSON [{"text": "...", "done": false}],
    # encrypted at rest like the title.
    steps_json = EncryptedTextField(blank=True, default="")

    class Meta:
        abstract = True

    @property
    def is_closed(self) -> bool:
        return self.status in CLOSED_STATUSES

    @property
    def steps(self) -> list[dict]:
        """The checklist as a list of {"text", "done"}; [] when there is none."""
        try:
            raw = json.loads(self.steps_json) if self.steps_json else []
        except ValueError:
            return []
        out = []
        for s in raw if isinstance(raw, list) else []:
            if isinstance(s, dict) and str(s.get("text") or "").strip():
                out.append({"text": str(s["text"]).strip()[:200], "done": bool(s.get("done"))})
        return out[:40]

    @steps.setter
    def steps(self, value) -> None:
        clean = []
        for s in value or []:
            if isinstance(s, str):
                s = {"text": s, "done": False}
            if isinstance(s, dict) and str(s.get("text") or "").strip():
                clean.append({"text": str(s["text"]).strip()[:200], "done": bool(s.get("done"))})
        self.steps_json = json.dumps(clean[:40], ensure_ascii=False) if clean else ""


class PrivateTask(TaskFields):
    """MD's personal tasks. Encrypted at rest. MD-only. Never sent to Laravel."""

    class Source(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        VOICE = "VOICE", "Voice"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="private_tasks")
    title = EncryptedTextField()
    notes = EncryptedTextField(blank=True, default="")
    announcement = EncryptedTextField(blank=True, default="")
    source = models.CharField(max_length=6, choices=Source.choices, default=Source.MANUAL)
    # One of the owner's own personal sections (never a work section): the folder it is filed in, if any.
    section = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL, related_name="private_tasks")
    # The occurrence this one was made from (a repeating item), so no occurrence is made twice.
    repeat_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="repeats")

    class Meta:
        indexes = [models.Index(fields=["owner", "status"]), models.Index(fields=["due_at"])]


class StaffMember(models.Model):
    """Cached TaskPanel directory entry (minimum allowed fields). external_id is the immutable TaskPanel staff key."""

    external_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    department = models.CharField(max_length=120, blank=True)
    designation = models.CharField(max_length=120, blank=True)
    active = models.BooleanField(default=True)
    on_leave = models.BooleanField(default=False)
    leave_until = models.DateField(null=True, blank=True)
    # From TaskPanel's own directory (gateway mode, Nov 2026): seniority, role there, and how much open work they hold.
    level = models.CharField(max_length=40, blank=True, default="")
    role = models.CharField(max_length=20, blank=True, default="")
    open_tasks = models.PositiveSmallIntegerField(default=0)
    # The panel's directory gives each person's phone and email too (their note, 28 Nov 2026): the phone is what
    # a WhatsApp text to a staff member goes to.
    phone = models.CharField(max_length=20, blank=True, default="")
    email = models.CharField(max_length=254, blank=True, default="")
    source = models.CharField(max_length=10, default="taskpanel")
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.department})" if self.department else self.name


class TaskCategory(models.Model):
    """TaskPanel task categories from the directory. TaskPanel enforces the category/department rules."""

    key = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    department = models.CharField(max_length=120, blank=True)
    active = models.BooleanField(default=True)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class SharedTask(TaskFields):
    """Work items (never personal ones): the MD's official tasks, work one team member gives another, a team
    member's own work, meetings between two people, and work delegated to TaskPanel staff.

    Who it is for: assignee_user (any JARVIS account) with assignee_type MD (the MD's own official list) or USER
    (anyone else), or a TaskPanel staff member (assignee_type STAFF). Who gave it: created_by. Visibility: the
    giver, the person it is for, and the MD (who sees all work); see services.visible_shared_qs."""

    class Assignee(models.TextChoices):
        MD = "MD", "MD"
        USER = "USER", "Team member"
        STAFF = "STAFF", "Staff"
        # Before the team (Nov 2026): the PA's and the manager's lists. Migration 0018 turned them into USER.
        PA = "PA", "PA"
        MG = "MG", "Manager"

    class Origin(models.TextChoices):
        PA_REQUEST = "PA_REQUEST", "Requested of the MD (accepted)"
        GIVEN = "GIVEN", "Given by one person to another"
        SELF = "SELF", "The person's own work"
        MEET = "MEET", "Meeting between the giver and this person"
        MD_DELEGATION = "MD_DELEGATION", "Delegated by MD"
        PA_DELEGATION = "PA_DELEGATION", "Delegated by PA"
        TASKPANEL_WEB = "TASKPANEL_WEB", "Assigned in TaskPanel"
        # Before the team (Nov 2026); migration 0018 turned these into GIVEN / SELF / MEET.
        MD_TO_PA = "MD_TO_PA", "Assigned by MD to PA"
        MD_MEET_PA = "MD_MEET_PA", "Meeting between MD and PA"
        PA_SELF = "PA_SELF", "PA's own task"
        MG_SELF = "MG_SELF", "Manager's own task"
        MD_TO_MG = "MD_TO_MG", "Assigned by MD to the manager"
        MG_TO_PA = "MG_TO_PA", "Assigned by the manager to the PA"
        PA_TO_MG = "PA_TO_MG", "Assigned by the PA to the manager"

    class Sync(models.TextChoices):
        NOT_REQUIRED = "NOT_REQUIRED", "Not required"
        PENDING = "PENDING", "Pending confirmation"
        SYNCED = "SYNCED", "Confirmed by TaskPanel"
        FAILED = "FAILED", "Not assigned"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Every word of the work is encrypted at rest (Nov 2026): the title in the deterministic form, so a lookup by
    # exact title still works; notes, the spoken instruction and the announcement randomised. See core/crypto.py.
    title = DeterministicEncryptedTextField()
    notes = EncryptedTextField(blank=True, default="")
    description = EncryptedTextField(blank=True, default="")  # full spoken instruction, kept as-is for TaskPanel
    announcement = EncryptedTextField(blank=True, default="")
    assignee_type = models.CharField(max_length=5, choices=Assignee.choices)
    # The JARVIS account this is for (assignee_type MD or USER); empty for TaskPanel staff work.
    assignee_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="assigned_tasks")
    staff = models.ForeignKey(StaffMember, null=True, blank=True, on_delete=models.PROTECT, related_name="tasks")
    category_key = models.CharField(max_length=64, blank=True, default="")
    origin = models.CharField(max_length=13, choices=Origin.choices)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="shared_created")
    # The work section it is filed in (GST, Accounts…), from the words or said outright; empty = not filed yet.
    section = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")

    # Projection of the canonical TaskPanel task (TaskPanel is the authority for staff tasks).
    remote_task_uuid = models.CharField(max_length=64, unique=True, null=True, blank=True)
    remote_legacy_id = models.CharField(max_length=32, blank=True, default="")  # e.g. T-123
    remote_status = models.CharField(max_length=20, blank=True, default="")  # todo/working/waiting/done
    remote_version = models.PositiveIntegerField(default=0)
    sync_revision = models.PositiveIntegerField(default=0)
    hold_reason = models.CharField(max_length=300, blank=True, default="")
    sync_state = models.CharField(max_length=12, choices=Sync.choices, default=Sync.NOT_REQUIRED)
    sync_error = models.CharField(max_length=300, blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)

    # Ring until seen (Nov 2026): when the person it is for saw it (tapped Seen, opened it, or answered JARVIS about
    # it), and by when they said they will do it ("kal shaam tak"). Both start again when it is given to someone else.
    seen_at = models.DateTimeField(null=True, blank=True)
    promise_date = models.DateField(null=True, blank=True)
    promise_at = models.DateTimeField(null=True, blank=True)  # set when a time was said, else only the day
    # The occurrence this one was made from (a repeating item), so no occurrence is made twice.
    repeat_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="repeats")
    # Whose hands it passed through: user ids, the giver first, then everyone it was given to in turn
    # ([Sir, Mansi, Nikki] when Mansi handed Sir's task on to Nikki). Shown as the chain on the task.
    handed = models.JSONField(default=list, blank=True)
    # "Nikki ko bolo Sharmaji wali meeting abhi arrange karwa de" (Nov 2026): this task asks its person to make a
    # change to another item (the meeting: its scope and id, a private or a shared one) and `arrange` holds the
    # change asked for ({"due_date", "due_time", "duration_minutes", "applied"}). The meeting stays as it is until
    # the person marks this done; then the change is applied once and everyone concerned is told.
    about_scope = models.CharField(max_length=8, blank=True, default="")
    about_id = models.UUIDField(null=True, blank=True)
    arrange = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [models.Index(fields=["assignee_type", "status"]), models.Index(fields=["due_at"]),
                   models.Index(fields=["assignee_user", "status"], name="core_shared_assigne_team_idx")]

    @property
    def promise_kind(self) -> str:
        return DueKind.TIMED if self.promise_at else DueKind.DATE if self.promise_date else DueKind.NONE


class TaskEvent(models.Model):
    """One step in a work item's life, recorded as it happens: who gave it, when it was seen, the date promised,
    when it moved, who it went to instead, when it was done. Read back as the task's history (never edited)."""

    class Kind(models.TextChoices):
        GIVEN = "GIVEN", "Given"
        ADDED = "ADDED", "Added"
        REQUESTED = "REQUESTED", "Requested and accepted"
        DELEGATED = "DELEGATED", "Given to staff"
        SEEN = "SEEN", "Seen"
        PROMISED = "PROMISED", "Promised a time"
        CANNOT = "CANNOT", "Can't do it"
        NOT_SEEN = "NOT_SEEN", "Not seen while it rang"
        RING_AGAIN = "RING_AGAIN", "Rang again"
        REASSIGNED = "REASSIGNED", "Given to someone else"
        MOVED = "MOVED", "Moved"
        STARTED = "STARTED", "Started"
        HOLD = "HOLD", "Put on hold"
        DONE = "DONE", "Done"
        REOPENED = "REOPENED", "Reopened"
        CANCELLED = "CANCELLED", "Cancelled"
        FILED = "FILED", "Filed in a section"
        NOTE = "NOTE", "Update"              # a short line from whoever has it or gave it ("bank closed today, kal subah")
        APPROVED = "APPROVED", "Approved"    # an approval item: yes
        DECLINED = "DECLINED", "Declined"    # an approval item: no

    task = models.ForeignKey(SharedTask, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # What the step needs to be told again: {"to": user id, "from": user id, "label": "tomorrow at 6 PM",
    # "label_hi": ..., "reason": ..., "staff": name}. Work items only: never anything personal.
    data = models.JSONField(default=dict, blank=True)
    # The words of an update (NOTE): task text, so encrypted at rest like the title.
    note = EncryptedTextField(blank=True, default="")
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["task", "at"])]


class TaskFile(models.Model):
    """A photo, a document or a voice note on a work item or a personal item (Nov 2026). The bytes live on disk,
    encrypted with the field key (core/filestore.py); the row holds only the name, the type and the size. Who may
    see it is whoever may see the item."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shared_task = models.ForeignKey(SharedTask, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    private_task = models.ForeignKey(PrivateTask, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100, default="application/octet-stream")
    size = models.PositiveIntegerField(default=0)
    stored = models.CharField(max_length=200)  # the file's name in the store (its id plus the kind's extension)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class TaskPanelLink(models.Model):
    """Delegated TaskPanel identity for a JARVIS user. The grant is encrypted at rest and never sent to the phone."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="taskpanel_link")
    actor_key = models.CharField(max_length=64)  # TaskPanel user_key of this person
    actor_name = models.CharField(max_length=120, blank=True)
    grant = EncryptedTextField()
    scopes = models.CharField(max_length=200, default="directory.read tasks.read tasks.create")
    expires_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    linked_at = models.DateTimeField(auto_now_add=True)

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes.split()


class IntegrationCommand(models.Model):
    """Durable command ledger. The id IS the TaskPanel command_id; retries always reuse it."""

    class State(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        SENDING = "SENDING", "Sending"
        SUCCEEDED = "SUCCEEDED", "Succeeded"
        REJECTED = "REJECTED", "Rejected"
        OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN", "Outcome unknown"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="integration_commands")
    type = models.CharField(max_length=30)
    task = models.ForeignKey(SharedTask, null=True, blank=True, on_delete=models.SET_NULL, related_name="commands")
    payload = models.JSONField()  # frozen at confirmation; never recomputed on retry
    payload_hash = models.CharField(max_length=64)
    state = models.CharField(max_length=15, choices=State.choices, default=State.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=60, blank=True, default="")
    error_message = models.CharField(max_length=300, blank=True, default="")
    result = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["state", "next_attempt_at"])]


class SyncCursor(models.Model):
    """Per-actor position in TaskPanel's published change feed."""

    link = models.OneToOneField(TaskPanelLink, on_delete=models.CASCADE, related_name="cursor")
    cursor = models.CharField(max_length=200, blank=True, default="")
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)


class EventInbox(models.Model):
    """Every applied TaskPanel event, so webhook + pull duplicates are applied once."""

    event_id = models.CharField(max_length=64, unique=True)
    event_type = models.CharField(max_length=40)
    task_uuid = models.CharField(max_length=64)
    sync_revision = models.PositiveIntegerField(default=0)
    received_at = models.DateTimeField(auto_now_add=True)


class TaskRequest(models.Model):
    """A PA proposal. Nothing changes for the MD until the MD accepts this exact payload."""

    class Kind(models.TextChoices):
        CREATE = "CREATE", "New task for MD"
        CHANGE = "CHANGE", "Change to MD task"

    class State(models.TextChoices):
        PENDING = "PENDING", "Awaiting MD"
        ACCEPTED = "ACCEPTED", "Accepted"
        DECLINED = "DECLINED", "Declined"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"
        CONFLICT = "CONFLICT", "Conflict"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=6, choices=Kind.choices)
    target = models.ForeignKey(SharedTask, null=True, blank=True, on_delete=models.CASCADE, related_name="change_requests")
    payload = models.JSONField()
    payload_hash = models.CharField(max_length=64)
    base_version = models.PositiveIntegerField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True, default="")
    state = models.CharField(max_length=9, choices=State.choices, default=State.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="requests_made")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="requests_decided"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True, default="")
    resulting_task = models.ForeignKey(SharedTask, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Message(models.Model):
    """A message between people on the team, kept for good: who sent it, to whom, when, and when each person saw it.
    The alert that rings and speaks it is the news of it and expires; this record does not. The words are encrypted
    at rest like a task's."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="messages_sent")
    text = EncryptedTextField()
    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.NORMAL)
    kind = models.CharField(max_length=8, default="message")  # "message", or "list" (a card sent as a message)
    sent_at = models.DateTimeField(auto_now_add=True)
    deliver_at = models.DateTimeField(null=True, blank=True)  # held until then ("kal subah bolna"), else at once

    class Meta:
        ordering = ["-sent_at"]
        indexes = [models.Index(fields=["sender", "sent_at"])]


class MessageReceipt(models.Model):
    """One person's copy of a message: when it reached their phone and when they saw it."""

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="receipts")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="messages_received")
    delivered_at = models.DateTimeField(null=True, blank=True)
    seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["message", "recipient"], name="unique_message_receipt")]
        indexes = [models.Index(fields=["recipient", "seen_at"])]


class WhatsAppMessage(models.Model):
    """A WhatsApp text JARVIS sends for someone through the watipro.in API (core/whatsapp.py, 28 Nov 2026): to which
    number, in whose words, when it was meant to go and what the API said. The words are encrypted at rest like a
    message's; the number stays plain so the row can be found by it."""

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"        # waiting for its moment, or for the worker's next try after a slip
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"        # the API refused it, or three tries slipped
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="whatsapp_messages")
    to_number = models.CharField(max_length=20)                           # digits with the country code: 919876543210
    to_name = models.CharField(max_length=120, blank=True, default="")    # who that is, as said back ("Nikki"); "" for a bare number
    text = EncryptedTextField()
    # When it is to go (null = at once, by the caller). After a slip the API calls temporary it becomes the worker's
    # next try, a minute on; a row meant for now that is still queued a minute later was left mid-send by a crash.
    send_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    api_message_id = models.CharField(max_length=120, blank=True, default="")
    error = models.CharField(max_length=300, blank=True, default="")      # the API's own words for the last failure
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "send_at"], name="core_whatsapp_due_idx")]


class Alert(models.Model):
    """Server-side alert feed (new requests, decisions, staff progress)."""

    class Kind(models.TextChoices):
        NEW_REQUEST = "NEW_REQUEST", "New request"
        TASK_ASSIGNED = "TASK_ASSIGNED", "Task assigned"
        REQUEST_DECIDED = "REQUEST_DECIDED", "Request decided"
        STAFF_UPDATE = "STAFF_UPDATE", "Staff update"
        INFO = "INFO", "Info"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="alerts")
    # Who it is from, when a person sent it (a message, a task given): they are told when it is seen.
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.NORMAL)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")          # a briefing can be a full paragraph
    spoken_text = models.TextField(blank=True, default="")
    # The same line in Devanagari, spoken instead when the recipient has been speaking Hindi (empty = English only).
    spoken_text_hi = models.TextField(blank=True, default="")
    ref_type = models.CharField(max_length=20, blank=True, default="")
    ref_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    # Told = spoken or shown to the person once (by the app or by the phone's background part); after that it is
    # never announced again by anybody. Acknowledged = seen or acted on; after that it leaves the lists.
    delivered_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    # "Later": hidden until this moment, then announced afresh (kept here so it survives the phone restarting).
    snoozed_until = models.DateTimeField(null=True, blank=True)
    # The one question JARVIS asks after this alert and what a yes does ({"kind": "move", "en": ..., "hi": ...,
    # "target": {...}}); empty = the standard question for its kind, if any (see services.alert_question).
    question = models.JSONField(null=True, blank=True)
    # Ring until seen (Nov 2026): work given and messages sent by a person ring the recipient's phone every few
    # minutes until they tap Seen (or open it, or answer JARVIS about it); after a while the sender is told it was
    # not seen. next_ring_at set = ringing is on (or a stop still has to reach the phones); see core/ringing.py.
    ring = models.BooleanField(default=False)
    seen_at = models.DateTimeField(null=True, blank=True)
    rings = models.PositiveSmallIntegerField(default=0)
    ring_started_at = models.DateTimeField(null=True, blank=True)
    next_ring_at = models.DateTimeField(null=True, blank=True)
    unseen_told_at = models.DateTimeField(null=True, blank=True)  # the sender was told "not seen yet"

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["recipient", "acknowledged_at"]),
                   models.Index(fields=["next_ring_at"], name="core_alert_ring_idx")]


class Session(models.Model):
    """One sign-in on one phone (Nov 2026). Every token JARVIS issues names its session (the "sid" claim); a request
    whose session has been signed out is refused at once, whatever the token says. "Where am I signed in?" is this
    table; "sign that phone out" sets revoked_at. The background part of the app shares the app's session."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sessions")
    device_id = models.CharField(max_length=64, blank=True, default="")   # the phone's own random id (AppDevice)
    name = models.CharField(max_length=80, blank=True, default="")        # "Xiaomi M2101K7BI"
    how = models.CharField(max_length=12, default="phone")                # "phone" (OTP) or "password"
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now_add=True)
    last_ip = models.CharField(max_length=45, blank=True, default="")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    revoked_why = models.CharField(max_length=20, blank=True, default="")  # "signed_out", "other_phone", "md", "replaced"

    class Meta:
        ordering = ["-last_seen_at"]
        indexes = [models.Index(fields=["user", "revoked_at"])]

    @property
    def active(self) -> bool:
        return self.revoked_at is None


class PushDevice(models.Model):
    """A phone that receives live push (Firebase Cloud Messaging) for one user. The token moves with the login."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_devices")
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(max_length=16, default="android")
    failures = models.PositiveSmallIntegerField(default=0)
    # The sign-in this token belongs to: signing that phone out drops its pushes with it.
    session = models.ForeignKey(Session, null=True, blank=True, on_delete=models.SET_NULL, related_name="push_devices")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ReminderAck(models.Model):
    """A reminder the person has seen or acted on: it leaves the lists for good."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.CharField(max_length=200)
    acknowledged_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="unique_reminder_ack")]


class ReminderTold(models.Model):
    """A reminder that was spoken or shown once (by the app, or by the phone's background part while the app was
    closed). Whoever handles it next sees this and does not say it again; it still sits in the list until seen."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.CharField(max_length=200)
    told_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="unique_reminder_told")]


class PhoneLog(models.Model):
    """What went wrong on a phone (errors, failed calls, crashes), sent by the app so a problem can be read here
    instead of guessed at. Short lines only; never task titles."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    level = models.CharField(max_length=8, default="error")
    where = models.CharField(max_length=80, blank=True, default="")
    message = models.CharField(max_length=500)
    at = models.DateTimeField()               # when it happened on the phone
    app_version = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]


class ReminderSnooze(models.Model):
    """"Later" for one reminder: it comes back at this moment as a fresh announcement. Kept on the server, so a phone
    restart does not lose it and the app and the phone's background part honour the same time."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.CharField(max_length=200)
    until = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="unique_reminder_snooze")]


class CommandReceipt(models.Model):
    """Idempotency: a retried request with the same key returns the original result."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.CharField(max_length=100)
    endpoint = models.CharField(max_length=100)
    request_hash = models.CharField(max_length=64)
    status_code = models.PositiveSmallIntegerField()
    response = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="unique_command_key")]


class AuditLog(models.Model):
    """Who did what. Never stores private task titles or secrets."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=60)
    target_type = models.CharField(max_length=30)
    target_id = models.CharField(max_length=64)
    detail = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Memory(models.Model):
    """What JARVIS knows about this person for good: what they asked it to remember ("I go to the gym at 7"), and,
    since 26 Nov 2026, what it learned by itself from the day's conversations (core/memory.py): who people are to
    them, how they like things done, their habits, and every correction they made. Every fact is in front of the
    brain on every turn, so a correction made once is never made twice.

    Owner-only and encrypted: the MD's memories never reach the PA, and the PA's never reach the MD. Learned facts
    are kept apart from the person's own notes (source) and can be forgotten in Settings like any note.
    """

    class Kind(models.TextChoices):
        NOTE = "note", "Note"                    # said in so many words: "yaad rakhna ki…"
        PERSON = "person", "Person"              # who someone is to the speaker
        PREFERENCE = "preference", "Preference"  # how they like things done
        HABIT = "habit", "Habit"                 # a regular pattern ("Mehta ji is always Friday 4 PM")
        CORRECTION = "correction", "Correction"  # a mistake JARVIS made once, and what was wanted instead

    class Source(models.TextChoices):
        SAID = "said", "Said by the speaker"
        LEARNED = "learned", "Learned by JARVIS"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memories")
    text = EncryptedTextField()
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.NOTE)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.SAID)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class Contact(models.Model):
    """A person JARVIS knows for this user who is not on the staff list (a client, a vendor, the CA...).

    Learned when the user says who someone is; owner-only and encrypted, like memories. It is what lets JARVIS
    say "I don't know any Aman" instead of quietly booking a meeting with nobody.
    """

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contacts")
    name = EncryptedTextField()
    note = EncryptedTextField(blank=True, default="")
    # The person's WhatsApp number (29 Nov 2026): digits with the country code, plain like a message's to_number so a
    # row can be found by it; "" when JARVIS only knows who they are.
    phone = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class UserPrefs(models.Model):
    """Settings shared by the app and the background listener. JARVIS can change them by voice."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="prefs")
    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class ConversationState(models.Model):
    """Short memory of the voice conversation for the phone's background listener: the card waiting for a
    yes/no, the options after "which one?", the missed reminders JARVIS offered to read.

    Encrypted at rest (it can hold a private task title) and forgotten after a few minutes of silence.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conversation_state")
    state_json = EncryptedTextField(blank=True, default="{}")
    updated_at = models.DateTimeField(auto_now=True)


class AiUsage(models.Model):
    """Daily AI counters per user, so spending stays visible and capped."""

    class Kind(models.TextChoices):
        COMMAND = "COMMAND", "Understanding a command"
        ANSWER = "ANSWER", "Answering a question"
        BRIEFING = "BRIEFING", "Briefing"
        VOICE = "VOICE", "Spoken reply (Grok voice); input_tokens holds characters"
        LIVE = "LIVE", "Live voice line (Grok realtime); requests = lines opened, output_tokens = seconds"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_usage")
    day = models.DateField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    requests = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveBigIntegerField(default=0)
    output_tokens = models.PositiveBigIntegerField(default=0)
    web_searches = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "day", "kind"], name="unique_ai_usage_day")]


class BrainThread(models.Model):
    """The day's conversation with the brain (core/act.py): what the speaker said and what JARVIS looked up and did,
    exactly as the model saw it, so "isko", "wo wali", "pehle wali baat" mean what they mean in a chat. One per
    person per day; encrypted at rest (it holds titles); nobody but the server reads it."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="brain_threads")
    day = models.DateField()
    messages_json = EncryptedTextField(blank=True, default="[]")
    turns = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    # The night after: the thread has been read for lasting facts (core/memory.py); never read for them twice.
    learned = models.BooleanField(default=False)
    # Each item's version as the brain last saw it in this thread (listed, looked up, or returned by a tool), by id:
    # a change on an item that moved meanwhile is refused with the item as it is now (28 Nov 2026).
    shown = models.JSONField(default=dict, blank=True)
    # The window the model reads (28 Nov 2026): messages from `anchor` on, the turns before it folded into `recap`
    # (in plain words), so a day's thread never slows every round; the whole day stays in messages_json.
    anchor = models.PositiveIntegerField(default=0)
    recap = EncryptedTextField(blank=True, default="")
    # Read after each conversation, not only at night (11 Dec 2026, his "remember everything, like Claude does"): the
    # messages before `learned_upto` have been read for lasting facts and the diary note; `learned_turns` is the turn
    # count then, so a thread with a new conversation is found without opening it.
    learned_upto = models.PositiveIntegerField(default=0)
    learned_turns = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "day"], name="unique_brain_thread_day")]


class ChatLine(models.Model):
    """One line of the chat screen (11 Dec 2026, his "I scroll up and half the chat is gone"): what he said and what
    JARVIS answered, as the phone showed it, kept on the server so the whole chat is there by day ("Today",
    "Yesterday", older as he scrolls up), on any phone. Owner-only and encrypted. Clear on the phone only clears the
    screen; Settings can delete it all."""

    class Role(models.TextChoices):
        USER = "user", "Speaker"
        JARVIS = "jarvis", "JARVIS"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_lines")
    client_id = models.CharField(max_length=64)   # the phone's own id for the line: sent twice, kept once
    role = models.CharField(max_length=8, choices=Role.choices)
    text = EncryptedTextField()
    tone = models.CharField(max_length=8, blank=True, default="")
    at = models.DateTimeField()
    day = models.DateField()                      # the local day it was said, for "Today" / "Yesterday"

    class Meta:
        ordering = ["at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "client_id"], name="unique_chat_line")]
        indexes = [models.Index(fields=["owner", "day"], name="chat_line_owner_day")]


class ConversationNote(models.Model):
    """The diary of conversations (11 Dec 2026): one note per conversation (a burst of talk, read about ten minutes after
    it went quiet), with what was talked about, what was decided and what was left open, the way a person remembers a
    talk. The last week's notes are in front of the brain on every turn; older ones are found with the past_talks
    lookup. Owner-only and encrypted, like memories; kept until deleted (Settings, or "ye bhool jao")."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="talk_notes")
    day = models.DateField()
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    text = EncryptedTextField()                         # topics and decisions, one or two plain sentences
    open_text = EncryptedTextField(blank=True, default="")  # what was left open, "" when nothing
    topics = EncryptedTextField(blank=True, default="")     # people and subjects, comma separated (for the lookup)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ended_at"]
        indexes = [models.Index(fields=["owner", "day"], name="talk_note_owner_day")]


class PendingAsk(models.Model):
    """What the brain asked and is waiting on (28 Nov 2026): a clash with the plan that carries each answer out, a
    "which one?" with the items it was between, a confirmation before a change. One open per person: the next turn
    is read against it, "haan" applies exactly the plan that was offered (after the items' versions are checked),
    and nothing is lost to a reconnect, a long pause or the day's thread starting again. Only ids are kept; titles
    are looked up live. The question as spoken is encrypted."""

    class Kind(models.TextChoices):
        CLASH = "clash", "A clash"
        WHICH = "which_one", "Which one"
        CONFIRM = "confirm", "A confirmation"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ANSWERED = "answered", "Answered"
        EXPIRED = "expired", "Expired"
        SUPERSEDED = "superseded", "Superseded"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pending_asks")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    spoken = EncryptedTextField(blank=True, default="")
    options = models.JSONField(default=list, blank=True)   # [{"key": "suggested", "id": "...", "label": "..."}]
    plan = models.JSONField(default=dict, blank=True)      # {"tool", "args", "suggested", "blockers", "versions", "then"}
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    utterance_id = models.CharField(max_length=80, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user"], condition=Q(status="open"), name="one_open_ask_per_user")]


class BrainRefs(models.Model):
    """The brain's running references for one person (28 Nov 2026): the item in focus ("isko", "ye"), the other
    item of a clash ("usko", "jo already hai"), the last list it named (for "pehli", "uske baad wali") and the last
    day word it resolved. Ids and kinds only; titles are looked up live, so nothing here needs encrypting. (The
    fixed engine's own ConversationState row is a different thing: the last card and cursor it showed.)"""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="brain_refs")
    focus = models.JSONField(null=True, blank=True)       # {"id": "...", "scope": "private|shared"}
    secondary = models.JSONField(null=True, blank=True)
    last_list = models.JSONField(null=True, blank=True)   # {"kind": "diary", "day": "YYYY-MM-DD", "ids": [...]}
    last_day = models.JSONField(null=True, blank=True)    # the last day word resolved: {"word", "date", "direction"}
    updated_at = models.DateTimeField(auto_now=True)


class BankCase(models.Model):
    """One correction the speaker made, kept as a regression case for the brain (26 Nov 2026): the turn as the model
    saw it (its open items, what it did and said), the words that corrected it, and what the correction turn then
    did (its tool calls and reply). `manage.py bank run` replays each case against the real model, without touching
    any data, and reports whether the model still reads the correction the same way. Encrypted: it holds titles."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bank_cases")
    day = models.DateField()
    said = EncryptedTextField()                                   # the correction, in the speaker's words
    before_json = EncryptedTextField(blank=True, default="[]")   # the messages of the turn being corrected, as sent and received
    turn_json = EncryptedTextField(blank=True, default="{}")     # the correction turn's first message (open items, the words)
    expected_json = EncryptedTextField(blank=True, default="{}") # {"tools": [{"name", "input"}], "say_en": "..."}
    learned = EncryptedTextField(blank=True, default="")         # the rule the correction taught, if the brain named one
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class TalkSession(models.Model):
    """One walkie-talkie talk: who started it, who was in it, how many turns and how long. Never the sound itself
    (nothing is recorded, by design); this is what the Recent list and Sir's team view show."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="talks_started")
    members = models.JSONField(default=list)  # user ids, the starter included
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    turns = models.PositiveIntegerField(default=0)   # presses of the button, all speakers together
    seconds = models.PositiveIntegerField(default=0)  # time somebody was talking
    last_speaker = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-started_at"]


class WalkiePresence(models.Model):
    """Whether a person's phone holds its walkie-talkie line open right now, and until when they asked for quiet.
    Written by the relay (manage.py walkie_server); read by the API for Sir's team view."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="walkie")
    connected = models.BooleanField(default=False)
    last_seen = models.DateTimeField(null=True, blank=True)
    quiet_until = models.DateTimeField(null=True, blank=True)


class Channel(models.TextChoices):
    """Who gets a new app version: the test phones first, everyone after "promote"."""
    PREVIEW = "preview", "Test phones only"
    PRODUCTION = "production", "Everyone"


class AppUpdate(models.Model):
    """One published version of the app's code (over the air, no APK). The files live in the update store,
    named by their content hash; this row is the manifest the phones receive (signed when they ask)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # the manifest id
    runtime_version = models.CharField(max_length=40)  # the native build it runs on (the APK's version)
    platform = models.CharField(max_length=10, default="android")
    channel = models.CharField(max_length=12, choices=Channel.choices, default=Channel.PREVIEW)
    created_at = models.DateTimeField()  # the manifest's createdAt: phones take only newer ones
    launch_asset = models.JSONField()  # {file, hash, key, contentType}
    assets = models.JSONField(default=list)  # [{file, hash, key, contentType, fileExtension}]
    expo_client = models.JSONField(default=dict)  # the app's public config (Constants.expoConfig on the phone)
    fingerprint = models.CharField(max_length=64)  # of the code and files: an identical publish is skipped
    commit = models.CharField(max_length=40, blank=True, default="")
    message = models.CharField(max_length=200, blank=True, default="")
    withdrawn = models.BooleanField(default=False)  # rolled back: never served again
    republished_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    promoted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["runtime_version", "platform", "withdrawn", "-created_at"], name="core_appupd_serve_idx")]


class AppApk(models.Model):
    """A new APK (needed only when native parts change). Phones on an older version are offered it: one tap."""

    version = models.CharField(max_length=40)
    file = models.CharField(max_length=120)  # its name in the update store's apk folder
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64)
    channel = models.CharField(max_length=12, choices=Channel.choices, default=Channel.PREVIEW)
    notes = models.CharField(max_length=200, blank=True, default="")
    withdrawn = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class AppDevice(models.Model):
    """A phone that asks for app updates. The id is random and made by the app; a test phone gets new versions
    before everyone else. Linked to whoever is signed in on it, so the list says whose phone is whose."""

    device_id = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="app_devices")
    model = models.CharField(max_length=80, blank=True, default="")
    runtime_version = models.CharField(max_length=40, blank=True, default="")
    update_id = models.CharField(max_length=40, blank=True, default="")  # the app code it runs now ("" = the APK's own)
    app_version = models.CharField(max_length=40, blank=True, default="")
    tester = models.BooleanField(default=False)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_seen"]
