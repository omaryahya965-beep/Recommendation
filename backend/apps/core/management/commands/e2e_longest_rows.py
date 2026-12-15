"""Rows with the LONGEST real labels for the layout tests (QA round 3, D4/D9).

Runs ONLY under config.settings.e2e, like e2e_reset. Round 2's layout tests
passed locally and failed live: the local data never showed the longest
English status labels ("More work needed — partially implemented") or the
longest month names ("28 September", "28 أغسطس"). This command inserts, in
the Finance department under one ratified report:

* one case in every status (both closed resolutions included), twice, so a
  register page holds ~40 realistic rows;
* binding deadlines on the 28th of September and of August (the longest
  dates in English and Arabic), some already past (overdue chip) and some
  within a week (due-soon chip);
* legacy-style rows: no optional trail events, empty optional fields.

Rows are inserted directly (layout data only, no workflow history needed).
Idempotent: a second run returns the same rows.

    set DJANGO_SETTINGS_MODULE=config.settings.e2e
    python manage.py e2e_longest_rows        # prints the ids as JSON
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from config.safety import assert_local_databases

TITLE = "E2E-LONGEST — تقرير الحالات بأطول التسميات"


def _next(month: int, today: date) -> date:
    candidate = date(today.year, month, 28)
    return candidate if candidate > today else date(today.year + 1, month, 28)


class Command(BaseCommand):
    help = "Insert one case per status with the longest dates (E2E settings only)."

    def handle(self, *args, **options):
        if not getattr(settings, "E2E_MODE", False):
            raise CommandError("e2e_longest_rows runs only with DJANGO_SETTINGS_MODULE=config.settings.e2e.")
        assert_local_databases(settings.DATABASES)

        from apps.accounts.models import User
        from apps.audits.models import AuditReport, Recommendation
        from apps.organizations.models import Department
        from apps.workflow.models import ActionPlan

        S = Recommendation.Status
        audit = User.objects.get(username="audit1")
        head = User.objects.get(username="head_finance")
        employee = User.objects.get(username="emp_finance1")
        finance = Department.objects.get(municipality=audit.municipality, name="الدائرة المالية")
        today = timezone.localdate()

        report = AuditReport.objects.filter(municipality=audit.municipality, title=TITLE).first()
        if report is None:
            report = AuditReport.objects.create(
                municipality=audit.municipality,
                department=finance,
                title=TITLE,
                engagement_type="assurance",
                created_by=audit,
                status=AuditReport.Status.RATIFIED,
                response_deadline=_next(9, today),
                council_approval_date=timezone.now(),
            )
            statuses = [status for status in S.values if status != S.DRAFT]
            months = (_next(9, today), _next(8, today), today - timedelta(days=12), today + timedelta(days=4))
            index = 0
            for round_ in range(2):
                for status in statuses:
                    resolutions = (
                        [Recommendation.Resolution.IMPLEMENTED, Recommendation.Resolution.DISAGREEMENT_ACCEPTED]
                        if status == S.CLOSED else [""]
                    )
                    for resolution in resolutions:
                        deadline = months[index % len(months)]
                        index += 1
                        rec = Recommendation.objects.create(
                            report=report,
                            text=f"العنوان:\nE2E-LONGEST {status} {round_ + 1}\nالوضع القائم:\nنص.\n",
                            risk_level=("high", "medium", "low")[index % 3],
                            priority_score=(index * 7) % 101,
                            status=status,
                            resolution=resolution,
                            closed_at=timezone.now() if status == S.CLOSED else None,
                        )
                        if status not in (S.PENDING_RESPONSE, S.RETURNED_FOR_REVISION, S.AUDIT_REVIEW, S.PENDING_COUNCIL):
                            ActionPlan.objects.create(
                                recommendation=rec,
                                responsible_employee=employee,
                                submitted_by=head,
                                target_date=deadline,
                                status=ActionPlan.Status.APPROVED,
                            )
        # A department response that is late (the longest English chip, D31).
        late = AuditReport.objects.filter(municipality=audit.municipality, title=f"{TITLE} — late").first()
        if late is None:
            late = AuditReport.objects.create(
                municipality=audit.municipality,
                department=finance,
                title=f"{TITLE} — late",
                engagement_type="assurance",
                created_by=audit,
                status=AuditReport.Status.PENDING_RESPONSE,
                response_deadline=today - timedelta(days=3),
            )
            for n in (1, 2):
                Recommendation.objects.create(
                    report=late,
                    text=f"العنوان:\nE2E-LONGEST late response {n}\nالوضع القائم:\nنص.\n",
                    risk_level="high",
                    status=S.PENDING_RESPONSE,
                )
        # G6: a report awaiting ratification, so the council's pending
        # approvals page shows its case table with the longest labels.
        council = AuditReport.objects.filter(municipality=audit.municipality, title=f"{TITLE} — council").first()
        if council is None:
            council = AuditReport.objects.create(
                municipality=audit.municipality,
                department=finance,
                title=f"{TITLE} — council",
                engagement_type="assurance",
                created_by=audit,
                status=AuditReport.Status.PENDING_COUNCIL,
                response_deadline=_next(8, today),
            )
            for n in range(1, 7):
                Recommendation.objects.create(
                    report=council,
                    text=f"العنوان:\nE2E-LONGEST awaiting ratification {n} — procurement controls\nالوضع القائم:\nنص.\n",
                    risk_level=("high", "medium", "low")[n % 3],
                    status=S.PENDING_COUNCIL,
                    is_recurring=n in (2, 3),
                    recurrence_confirmed=n == 3,
                )
        ids = list(report.recommendations.order_by("id").values_list("id", flat=True))
        late_ids = list(late.recommendations.order_by("id").values_list("id", flat=True))
        self.stdout.write(json.dumps({
            "report": report.id, "recommendations": ids, "late_report": late.id, "late": late_ids,
            "council_report": council.id,
        }))
