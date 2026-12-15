"""Review finding 8 (G7): rows rebuilt from fallbacks are marked.

A past-period follow-up report can change for a legacy row with partial
history: the issue date falls back to the report's issue entry, then to the
record's creation; the status falls back to the next change's `from_status`,
then to the current status; the plan date can come from the plan row. The
behaviour is kept, and each such row says so (`reconstructed`, with the
reasons); the totals count them.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.core.models import AuditTrail
from apps.core.testing import drive_to_in_progress, make_world
from apps.followup.services import build_followup_snapshot
from apps.followup.test_overdue_definition import strip_issue_history


class ReconstructedRowTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        drive_to_in_progress(self.users, self.report, self.rec)
        self.today = timezone.localdate()

    def item(self):
        snapshot = build_followup_snapshot(self.muni, self.today - timedelta(days=30), self.today)
        return snapshot, next(item for item in snapshot["items"] if item["id"] == self.rec.id)

    def test_a_row_with_full_history_is_not_reconstructed(self):
        snapshot, item = self.item()
        self.assertEqual(item["reconstructed"], [])
        self.assertEqual(snapshot["totals"]["reconstructed"], 0)

    def test_missing_issue_entry_is_marked(self):
        strip_issue_history(self.rec)
        snapshot, item = self.item()
        self.assertIn("issue_date", item["reconstructed"])
        self.assertEqual(snapshot["totals"]["reconstructed"], 1)

    def test_missing_plan_entry_is_marked(self):
        strip_issue_history(self.rec, plan_entry=True)
        _snapshot, item = self.item()
        self.assertIn("plan_date", item["reconstructed"])

    def test_no_history_at_all_is_marked(self):
        AuditTrail.objects.filter(recommendation=self.rec).delete()
        AuditTrail.objects.filter(report=self.report).delete()
        _snapshot, item = self.item()
        self.assertIn("no_history", item["reconstructed"])
