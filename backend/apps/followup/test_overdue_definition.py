"""QA round 3, D28: one overdue definition everywhere.

The live follow-up report showed 0 overdue while the dashboard and analytics
showed 1. The case (REC-0042) was a legacy record whose audit trail had status
changes but no "issued" entry (`to_status = pending_response`), and the
follow-up report only counted cases with that entry.
"""
from datetime import datetime, time, timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audits.models import AuditReport, Recommendation
from apps.core.models import AuditTrail
from apps.core.testing import drive_to_in_progress, finish_steps_and_evidence, make_world, submit_to_audit
from apps.followup.services import build_followup_snapshot
from apps.workflow.models import ActionPlan
from apps.workflow.overdue import days_overdue, is_overdue_on

S = Recommendation.Status
TIMEZONES = ("America/Los_Angeles", "UTC", "Pacific/Kiritimati")


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def strip_issue_history(rec, *, plan_entry=False):
    """Make a case look like legacy data: no issued event (and optionally no
    plan-submitted event) in its trail. Trail rows are append-only through the
    model, so the queryset is used, as an import of old data would."""
    AuditTrail.objects.filter(recommendation=rec, metadata__to_status=S.PENDING_RESPONSE).delete()
    AuditTrail.objects.filter(report=rec.report, action="report_submitted_to_department").delete()
    if plan_entry:
        AuditTrail.objects.filter(recommendation=rec, action="action_plan_submitted").delete()


class OverdueDefinitionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        drive_to_in_progress(self.users, self.report, self.rec)
        self.today = timezone.localdate()
        ActionPlan.objects.filter(recommendation=self.rec).update(target_date=self.today - timedelta(days=80))

    def counts(self):
        """Overdue as the dashboard, analytics and follow-up report state it."""
        audit = client_for(self.users["audit"])
        dashboard = audit.get("/api/dashboard/").data
        analytics = audit.get("/api/analytics/").data
        followup = audit.post(
            "/api/followup-reports/preview/",
            {"period_start": str(self.today - timedelta(days=30)), "period_end": str(self.today)},
            format="json",
        ).data
        register = audit.get("/api/recommendations/?overdue=true").data["count"]
        return {
            "dashboard": dashboard["action_center"]["overdue"]["count"],
            "dashboard_stats": dashboard["stats"]["overdue"],
            "analytics": analytics["totals"]["overdue"],
            "followup": followup["snapshot"]["totals"]["overdue"],
            "register": register,
        }

    def test_legacy_case_without_issued_event_is_in_the_followup_report(self):
        strip_issue_history(self.rec)
        snapshot = build_followup_snapshot(self.muni, self.today - timedelta(days=30), self.today)
        refs = [item["id"] for item in snapshot["items"]]
        self.assertIn(self.rec.id, refs)
        self.assertEqual(snapshot["totals"]["overdue"], 1)

    def test_legacy_case_without_plan_event_uses_the_plan_date(self):
        strip_issue_history(self.rec, plan_entry=True)
        snapshot = build_followup_snapshot(self.muni, self.today - timedelta(days=30), self.today)
        item = next(item for item in snapshot["items"] if item["id"] == self.rec.id)
        self.assertTrue(item["overdue"])
        self.assertEqual(item["days_overdue"], 80)

    def test_every_view_gives_the_same_overdue_number(self):
        self.assertEqual(set(self.counts().values()), {1})
        strip_issue_history(self.rec, plan_entry=True)
        cache.clear()
        self.assertEqual(set(self.counts().values()), {1})

    def test_waiting_on_audit_is_never_overdue_anywhere(self):
        finish_steps_and_evidence(self.users, self.rec)
        submit_to_audit(self.users, self.rec)
        self.assertEqual(Recommendation.objects.get(pk=self.rec.pk).status, S.SUBMITTED_FOR_VERIFICATION)
        self.assertEqual(set(self.counts().values()), {0})

    def test_shared_helpers(self):
        self.assertTrue(is_overdue_on(S.IN_PROGRESS, self.today - timedelta(days=1), self.today))
        self.assertFalse(is_overdue_on(S.IN_PROGRESS, self.today, self.today))
        self.assertFalse(is_overdue_on(S.CLOSURE_REVIEW, self.today - timedelta(days=9), self.today))
        self.assertEqual(days_overdue(S.PARTIAL, self.today - timedelta(days=80), self.today), 80)
        self.assertEqual(days_overdue(S.IN_PROGRESS, None, self.today), 0)


class PeriodBoundaryTests(TestCase):
    """A legacy case issued on a period's first or last day belongs to it, in
    every time zone."""

    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        drive_to_in_progress(self.users, self.report, self.rec)
        strip_issue_history(self.rec, plan_entry=True)

    def place(self, issue_day):
        tz = timezone.get_current_timezone()
        issued = timezone.make_aware(datetime.combine(issue_day, time(0, 0, 1)), tz)
        Recommendation.objects.filter(pk=self.rec.pk).update(created_at=issued)
        # Every remaining status change happened after the issue moment.
        AuditTrail.objects.filter(recommendation=self.rec).update(created_at=issued + timedelta(hours=1))
        ActionPlan.objects.filter(recommendation=self.rec).update(target_date=issue_day + timedelta(days=1))

    def ids(self, start, end):
        return [item["id"] for item in build_followup_snapshot(self.muni, start, end)["items"]]

    def test_issue_day_on_each_edge(self):
        for name in TIMEZONES:
            with self.subTest(timezone=name), timezone.override(name):
                today = timezone.localdate()
                issue_day = today - timedelta(days=10)
                self.place(issue_day)
                # Period ends on the issue day.
                self.assertIn(self.rec.id, self.ids(issue_day - timedelta(days=5), issue_day))
                # Period starts on the issue day.
                self.assertIn(self.rec.id, self.ids(issue_day, issue_day + timedelta(days=3)))
                # Period ends the day before: not yet issued.
                self.assertNotIn(self.rec.id, self.ids(issue_day - timedelta(days=5), issue_day - timedelta(days=1)))

    def test_overdue_as_of_the_period_end(self):
        for name in TIMEZONES:
            with self.subTest(timezone=name), timezone.override(name):
                today = timezone.localdate()
                issue_day = today - timedelta(days=10)
                self.place(issue_day)
                deadline = issue_day + timedelta(days=1)
                on_deadline = build_followup_snapshot(self.muni, issue_day, deadline)
                after = build_followup_snapshot(self.muni, issue_day, deadline + timedelta(days=1))
                self.assertEqual(on_deadline["totals"]["overdue"], 0)
                self.assertEqual(after["totals"]["overdue"], 1)


class ReportIssueDateFallbackTests(TestCase):
    """A case with no issue entry of its own is issued when its report was."""

    def test_report_entry_dates_the_case(self):
        muni, dept, users, report, rec = make_world()
        drive_to_in_progress(users, report, rec)
        AuditTrail.objects.filter(recommendation=rec, metadata__to_status=S.PENDING_RESPONSE).delete()
        today = timezone.localdate()
        snapshot = build_followup_snapshot(muni, today, today)
        self.assertIn(rec.id, [item["id"] for item in snapshot["items"]])
        self.assertEqual(AuditReport.objects.get(pk=report.pk).status, AuditReport.Status.RATIFIED)
