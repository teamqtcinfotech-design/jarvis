"""The client demo set (1 Dec 2026): the MD's own diary laid over the demo day so every question on the list has one
true answer. Dates are relative to the demo day (today unless --day says otherwise), so it can be seeded the morning
of the demo or the evening before.

    python manage.py seed_demo --clean --dry-run          # the plan only: what would go and what would come
    python manage.py seed_demo --clean                    # do it (the MD's own items and the brain's day are wiped first)
    python manage.py seed_demo --clean --day 2026-12-03   # the demo is on the 3rd: "today" means that day

What the day looks like (T = the demo day):
  T      10:00 meeting (Sharma ji) · 11:00 call (CA) · 14:30 meeting (Mehta ji) · 16:00 meeting (bank manager) · 17:30 a reminder
         NOTHING between 12:00 and 13:00 — the one he moves tomorrow's meeting into ("use aaj 12 se 1 shift kar do") fits with no clash
         3 tasks without a time (one urgent) and one payment
  T+1    exactly ONE item, a meeting at 11:00 (Gupta ji) — "kal ka ek hi task hoga": he shifts it to today
  T-1    one task still pending (Demat format) and a meeting already done (Rohtash sir)
  T-3    one more task still pending (SBI OTP) → "purane kitne task pending hain" = 2, "dono aaj kar do"
  T-2    a task done two days ago (Pan drive)
  T+2…T+9, T+30  the rest of the week and next month, a personal item, two items with no date
  Contacts: Mehta ji and Gupta ji (no numbers: "Mehta ji ka number 98765 43210 hai" saves one live)

The ONE clash on the list: "aaj 10 baje Verma ji ke saath meeting rakh do" runs into Sharma ji at 10:00.
--clean removes only the MD's own items (private tasks, work on his own list), his contacts, and the brain's day
(thread, open asks, refs, told reminders). Staff work in the panel is real and is never touched.
"""
from datetime import date, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core import services
from core import timeutils as tu
from core.models import (
    BrainRefs, BrainThread, Contact, ConversationState, Kind, PendingAsk, Priority, PrivateTask, ReminderAck, ReminderTold,
    SharedTask, Status, User,
)

# (day offset, time or None, minutes, kind, priority, section, title, done, amount)
PLAN = [
    # the demo day
    (0, time(10, 0), 45, Kind.MEETING, Priority.HIGH, "Office", "Meeting with Sharma ji – site plan", False, None),
    (0, time(11, 0), 30, Kind.CALL, Priority.NORMAL, "Office", "Call with the CA – GST filing", False, None),
    (0, time(14, 30), 30, Kind.MEETING, Priority.NORMAL, "Office", "Meeting with Mehta ji – tour & travels contract", False, None),
    (0, time(16, 0), 30, Kind.MEETING, Priority.HIGH, "Office", "Meeting with the bank manager – loan papers", False, None),
    (0, time(17, 30), 15, Kind.TASK, Priority.NORMAL, "Personal", "Doctor ko call karna hai", False, None),
    (0, None, None, Kind.TASK, Priority.URGENT, "Office", "Appointment letters sign karne hain", False, None),
    (0, None, None, Kind.TASK, Priority.NORMAL, "Office", "Franchise partners ko FIM list bhejni hai", False, None),
    (0, None, None, Kind.TASK, Priority.NORMAL, "Farmhouse", "Farmhouse ke liye electrician bulana hai", False, None),
    (0, None, None, Kind.PAYMENT, Priority.NORMAL, "Office", "Office ka electricity bill", False, 18400),
    # tomorrow: one item only, a meeting
    (1, time(11, 0), 45, Kind.MEETING, Priority.NORMAL, "Office", "Meeting with Gupta ji – tour & travels letterhead", False, None),
    # yesterday: one pending task, one meeting done
    (-1, None, None, Kind.TASK, Priority.HIGH, "Office", "Demat format update karna hai", False, None),
    (-1, time(15, 0), 30, Kind.MEETING, Priority.NORMAL, "Office", "Meeting with Rohtash sir – software update", True, None),
    # earlier: one more pending task, one done
    (-3, None, None, Kind.TASK, Priority.NORMAL, "Office", "SBI ka OTP mail par aane ka set karwana hai", False, None),
    (-2, None, None, Kind.TASK, Priority.NORMAL, "Office", "Pen drive ka data save karna hai", True, None),
    # the rest of the week
    (2, time(12, 0), 30, Kind.MEETING, Priority.NORMAL, "Farmhouse", "Meeting with the architect – farmhouse gate", False, None),
    (2, None, None, Kind.TASK, Priority.HIGH, "Office", "Car insurance renewal ke papers dene hain", False, None),
    (3, time(10, 30), 20, Kind.CALL, Priority.NORMAL, "Farmhouse", "Call with the Pune vendor – chairs quotation", False, None),
    (4, None, None, Kind.TASK, Priority.NORMAL, "Office", "Staff ki attendance sheet review karni hai", False, None),
    (5, time(17, 0), 45, Kind.TASK, Priority.NORMAL, "Personal", "Dentist appointment", False, None),
    # next week and next month
    (7, time(11, 0), 60, Kind.MEETING, Priority.HIGH, "Office", "Board meeting – Q4 numbers", False, None),
    (9, None, None, Kind.PAYMENT, Priority.HIGH, "Office", "GST file karna hai", False, 142000),
    (30, time(11, 0), 60, Kind.MEETING, Priority.NORMAL, "Office", "Meeting with the auditor – year end", False, None),
    # no date
    (None, None, None, Kind.TASK, Priority.LOW, "Farmhouse", "Solar panel ka quotation lena hai", False, None),
    (None, None, None, Kind.TASK, Priority.LOW, "Office", "Office ke liye naya printer dekhna hai", False, None),
]

CONTACTS = [("Mehta ji", "Tour & Travels"), ("Gupta ji", "Letterhead printer")]


class Command(BaseCommand):
    help = "Lay the client demo set over the demo day for the MD (his own items only)."

    def add_arguments(self, parser):
        parser.add_argument("--day", default="", help="the demo day (YYYY-MM-DD); today when left out")
        parser.add_argument("--clean", action="store_true", help="first remove the MD's own items, contacts and the brain's day")
        parser.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")

    def handle(self, *args, **opts):
        md = User.objects.filter(role=User.Role.MD, is_active=True).first()
        if md is None:
            raise CommandError("no MD account in this database")
        try:
            day0 = date.fromisoformat(opts["day"]) if opts["day"] else tu.today_local()
        except ValueError:
            raise CommandError("--day must be YYYY-MM-DD") from None
        dry = opts["dry_run"]
        self.stdout.write(f"{'(plan only) ' if dry else ''}demo day {day0:%A %d %B %Y} for {md.spoken_name}")
        if opts["clean"]:
            self._clean(md, dry)
        for offset, when, minutes, kind, priority, section, title, done, amount in PLAN:
            day = day0 + timedelta(days=offset) if offset is not None else None
            when_s = f" {when:%H:%M}" if when else ""
            day_s = f"{day}" if day else "no date   "
            flag = " DONE" if done else (" LATE" if day and day < day0 else "")
            self.stdout.write(f"  {day_s}{when_s:<6} {kind:<8} {priority:<7}{flag:<5} {title} [{section}]")
        for name, note in CONTACTS:
            self.stdout.write(f"  contact {name} ({note})")
        if dry:
            return
        made = 0
        with transaction.atomic():
            for offset, when, minutes, kind, priority, section, title, done, amount in PLAN:
                day = day0 + timedelta(days=offset) if offset is not None else None
                data = {"title": title, "kind": kind, "priority": priority, "section": section}
                if day:
                    data["due_date"] = day
                if when:
                    data["due_time"] = when
                if minutes:
                    data["duration_minutes"] = minutes
                if amount:
                    data["amount"] = amount
                task = services.create_private_task(md, data)
                if done:
                    task = services.update_private_task(md, task.id, {"status": Status.COMPLETED}, task.version)
                    finished = tu.combine_local(day, (when or time(18, 0))) + timedelta(minutes=minutes or 30)
                    PrivateTask.objects.filter(id=task.id).update(completed_at=finished)
                made += 1
            for name, note in CONTACTS:
                services.add_contact(md, name, note)
        self.stdout.write(self.style.SUCCESS(f"{made} items and {len(CONTACTS)} contacts for {md.spoken_name}; demo day {day0}."))

    def _clean(self, md: User, dry: bool) -> None:
        own_work = SharedTask.objects.filter(assignee_user=md)
        parts = [
            ("the MD's own items", PrivateTask.objects.filter(owner=md)),
            ("work on his own list", own_work),
            ("his contacts", Contact.objects.filter(owner=md)),
            ("the brain's day", BrainThread.objects.filter(user=md)),
            ("open asks", PendingAsk.objects.filter(user=md)),
            ("what the brain pointed at", BrainRefs.objects.filter(user=md)),
            ("reminders told", ReminderTold.objects.filter(user=md)),
            ("reminders answered", ReminderAck.objects.filter(user=md)),
            ("the saved conversation", ConversationState.objects.filter(user=md)),
        ]
        for label, qs in parts:
            self.stdout.write(f"  {'would remove' if dry else 'removing'} {qs.count()} of {label}")
        if dry:
            return
        with transaction.atomic():
            for _label, qs in parts:
                qs.delete()
