"""seed_demo (1 Dec 2026): the client demo set over the demo day, the MD's own items only."""
from datetime import time, timedelta
from io import StringIO

from django.core.management import call_command

from core import services
from core import timeutils as tu
from core.models import Contact, Kind, PrivateTask, SharedTask, StaffMember, Status
from core.tests import SECRET, BaseCase


class SeedDemoTests(BaseCase):
    def run_seed(self, *args):
        out = StringIO()
        call_command("seed_demo", *args, stdout=out)
        return out.getvalue()

    def own(self):
        return PrivateTask.objects.filter(owner=self.md)

    def test_the_demo_day_as_promised(self):
        today = tu.today_local()
        staff = StaffMember.objects.filter(active=True).exclude(external_id__in=services.own_actor_keys()).first()
        real, _cmd = services.delegate_to_staff(self.md, {"title": "Panel work that stays", "kind": Kind.TASK, "due_date": today}, staff, description="x")
        # the plan only: nothing goes, nothing comes
        out = self.run_seed("--clean", "--dry-run")
        self.assertIn("(plan only)", out)
        self.assertIn("would remove 1 of the MD's own items", out)
        self.assertTrue(self.own().filter(id=self.private.id).exists())        # (titles are encrypted: never filter on them)
        self.assertEqual(Contact.objects.filter(owner=self.md).count(), 0)

        out = self.run_seed("--clean")
        self.assertIn("24 items and 2 contacts", out)
        self.assertFalse(self.own().filter(id=self.private.id).exists())       # his earlier items went
        self.assertTrue(SharedTask.objects.filter(id=real.id).exists())        # the staff's panel work did not
        self.assertEqual(self.own().count(), 24)
        self.assertNotIn(SECRET, [t.title for t in self.own()])
        # tomorrow: exactly one item, and it is a meeting
        tomorrow = self.own().filter(due_date=today + timedelta(days=1))
        self.assertEqual([t.kind for t in tomorrow], [Kind.MEETING])
        # today: nothing between 12:00 and 13:00, so the moved meeting lands there with no clash
        noon, one = tu.combine_local(today, time(12, 0)), tu.combine_local(today, time(13, 0))
        today_timed = self.own().filter(due_date=today, due_at__isnull=False)
        self.assertEqual(today_timed.count(), 5)
        self.assertFalse(any(noon <= t.due_at < one for t in today_timed))
        self.assertFalse(any(t.scheduled_start and t.scheduled_start < one and t.scheduled_end > noon for t in today_timed))
        # old pending tasks: two; done items: two, finished on their own days
        late = self.own().filter(due_date__lt=today, status=Status.OPEN)
        self.assertEqual(sorted(t.title for t in late), ["Demat format update karna hai", "SBI ka OTP mail par aane ka set karwana hai"])
        done = self.own().filter(status=Status.COMPLETED)
        self.assertEqual(done.count(), 2)
        self.assertTrue(all(tu.to_local(t.completed_at).date() < today for t in done))
        self.assertEqual(self.own().filter(due_date__isnull=True).count(), 2)
        self.assertEqual(self.own().filter(kind=Kind.PAYMENT, amount=18400).count(), 1)
        self.assertEqual(sorted(c.name for c in Contact.objects.filter(owner=self.md)), ["Gupta ji", "Mehta ji"])
        # again with --clean: the same set, not a double
        self.run_seed("--clean")
        self.assertEqual(self.own().count(), 24)
        self.assertEqual(Contact.objects.filter(owner=self.md).count(), 2)

    def test_the_demo_day_can_be_another_day(self):
        today = tu.today_local()
        day = today + timedelta(days=2)
        self.run_seed("--clean", "--day", day.isoformat())
        tomorrow = self.own().filter(due_date=day + timedelta(days=1))
        self.assertEqual([t.kind for t in tomorrow], [Kind.MEETING])
        self.assertEqual(self.own().filter(due_date=day, due_at__isnull=False).count(), 5)
        self.assertEqual(self.own().filter(due_date__lt=day, status=Status.OPEN).count(), 2)
