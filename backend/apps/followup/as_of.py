"""Where every recommendation stood at a moment in the past.

A follow-up report for March must describe the register on 31 March, not
today. Nothing here reads a recommendation's current status for that: the
append-only AuditTrail records every status change (`metadata.to_status`),
so the status at any moment is the last transition at or before it. The
action-plan target date in force at that moment comes from the
`action_plan_submitted` entries, and the verification deadline (W1) from the
verification decisions recorded by then.

Everything is computed with correlated subqueries in one query; the existing
(recommendation, created_at) index on AuditTrail serves them.

Rows without any status history (data created outside the workflow
services) fall back to their current state and are flagged
`history_incomplete`, so a report never silently mixes the two.

Legacy rows with a partial history (D28: status changes but no "issued"
entry, or no "plan submitted" entry) are dated by the report's own issue
entry, then by the record's creation; the status before the first recorded
change is that change's `from_status`; the plan date is the plan's own when
no plan entry exists, or when no plan was submitted after the moment. Overdue itself is `apps.workflow.overdue`, the same
definition as the dashboards.
"""
from __future__ import annotations

from datetime import date, datetime, time

from django.db.models import Exists, OuterRef, Subquery
from django.db.models.fields.json import KT
from django.utils import timezone

from apps.audits.models import (
    AUDIT_QUEUE_STATUSES,
    COUNCIL_QUEUE_STATUSES,
    DEPARTMENT_DEADLINE_STATUSES,
    RETURNED_WORK_DECISIONS,
    Recommendation,
)
from apps.core.models import AuditTrail
from apps.workflow.models import VerificationDecision
from apps.workflow.overdue import days_overdue, is_late_in_review_on, is_overdue_on

S = Recommendation.Status
RESPONSE_STATUSES = (S.PENDING_RESPONSE, S.RETURNED_FOR_REVISION)


def period_bounds(period_start: date, period_end: date, now: datetime | None = None):
    """(start of the first day, end of the last day) in local time. The end
    is clamped to now: a period that has not finished is reported as of now."""
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(period_start, time.min), tz)
    end = timezone.make_aware(datetime.combine(period_end, time.max), tz)
    return start, min(end, now or timezone.now())


def _status_at(moment, inclusive: bool):
    trail = AuditTrail.objects.filter(
        recommendation=OuterRef("pk"), metadata__has_key="to_status"
    )
    trail = trail.filter(created_at__lte=moment) if inclusive else trail.filter(created_at__lt=moment)
    return Subquery(
        trail.order_by("-created_at", "-id")
        .annotate(_to_status=KT("metadata__to_status"))
        .values("_to_status")[:1]
    )


def _status_before_next_change(moment, inclusive: bool):
    """`from_status` of the first change after `moment`: the status in force
    at `moment` when no earlier change is recorded."""
    trail = AuditTrail.objects.filter(recommendation=OuterRef("pk"), metadata__has_key="from_status")
    trail = trail.filter(created_at__gt=moment) if inclusive else trail.filter(created_at__gte=moment)
    return Subquery(
        trail.order_by("created_at", "id")
        .annotate(_from_status=KT("metadata__from_status"))
        .values("_from_status")[:1]
    )


def annotate_as_of(queryset, period_start_at, as_of):
    """Adds the state at the start and at the end of the period to each row."""
    issued = (
        AuditTrail.objects.filter(recommendation=OuterRef("pk"))
        .annotate(_to_status=KT("metadata__to_status"))
        .filter(_to_status=S.PENDING_RESPONSE)
        .order_by("created_at", "id")
    )
    report_issued = AuditTrail.objects.filter(
        report=OuterRef("report"), action="report_submitted_to_department"
    ).order_by("created_at", "id")
    plan_history = AuditTrail.objects.filter(recommendation=OuterRef("pk"), action="action_plan_submitted")
    history = AuditTrail.objects.filter(recommendation=OuterRef("pk"), metadata__has_key="to_status")
    plan_target = (
        AuditTrail.objects.filter(
            recommendation=OuterRef("pk"), action="action_plan_submitted", created_at__lte=as_of
        )
        .order_by("-created_at", "-id")
        .annotate(_target=KT("metadata__target_date"))
        .values("_target")[:1]
    )
    verification = VerificationDecision.objects.filter(
        recommendation=OuterRef("pk"), created_at__lte=as_of
    ).order_by("-created_at", "-id")
    return queryset.annotate(
        status_at_end=_status_at(as_of, inclusive=True),
        status_at_start=_status_at(period_start_at, inclusive=False),
        status_before_end=_status_before_next_change(as_of, inclusive=True),
        status_before_start=_status_before_next_change(period_start_at, inclusive=False),
        issued_at=Subquery(issued.values("created_at")[:1]),
        report_issued_at=Subquery(report_issued.values("created_at")[:1]),
        has_history=Exists(history),
        has_plan_history=Exists(plan_history),
        plan_resubmitted_after=Exists(plan_history.filter(created_at__gt=as_of)),
        plan_target_at_end=Subquery(plan_target),
        verification_decision_at_end=Subquery(verification.values("decision")[:1]),
        verification_deadline_at_end=Subquery(verification.values("action_deadline")[:1]),
    )


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _plan(rec):
    try:
        return rec.action_plan
    except Recommendation.action_plan.RelatedObjectDoesNotExist:
        return None


def case_as_of(rec, period_start_at, as_of):
    """The case as it stood at `as_of`, or None if it was not on the register
    during the period (not issued yet, or closed before the period began)."""
    as_of_date = timezone.localtime(as_of).date()
    period_start_date = timezone.localtime(period_start_at).date()
    legacy = not rec.has_history
    plan = _plan(rec)
    # Review G7: which values were rebuilt from a fallback, not the trail.
    reconstructed = set()

    if legacy:
        reconstructed.add("no_history")
        if rec.status == S.DRAFT or rec.created_at > as_of:
            return None
        status_end = rec.status
        status_start = rec.status if rec.created_at < period_start_at else None
        issued_at = rec.created_at
    else:
        # D28: a trail without the issue entry is dated by the report's issue
        # entry, then by the record's creation.
        issued_at = rec.issued_at or getattr(rec, "report_issued_at", None) or rec.created_at
        if rec.issued_at is None:
            reconstructed.add("issue_date")
        if issued_at > as_of:
            return None
        status_end = rec.status_at_end or getattr(rec, "status_before_end", None) or rec.status
        if not rec.status_at_end:
            reconstructed.add("status")
        status_start = rec.status_at_start
        if status_start is None and issued_at < period_start_at:
            status_start = getattr(rec, "status_before_start", None) or rec.status
            reconstructed.add("status")
    if status_end == S.DRAFT:
        return None

    closed_at = rec.closed_at if rec.closed_at and rec.closed_at <= as_of else None
    if status_end == S.CLOSED and closed_at is None and legacy:
        closed_at = rec.closed_at or rec.updated_at
    if closed_at is not None and closed_at < period_start_at:
        return None  # closed before the period opened

    # The deadline the department was held to at that moment (W1), counted
    # only while the department owned the next action (W2).
    plan_target = _parse_date(rec.plan_target_at_end)
    if plan is not None:
        if plan_target is None and (legacy or not getattr(rec, "has_plan_history", True)):
            plan_target = plan.target_date
            if plan_target is not None:
                reconstructed.add("plan_date")
        elif plan_target is not None and not getattr(rec, "plan_resubmitted_after", True):
            # No submission since `as_of`: the plan row is the plan that was in
            # force (legacy rows had their date edited without a trail entry).
            if plan.target_date != plan_target:
                reconstructed.add("plan_date")
            plan_target = plan.target_date
    deadline, source = None, None
    if status_end in DEPARTMENT_DEADLINE_STATUSES:
        if rec.verification_decision_at_end in RETURNED_WORK_DECISIONS and rec.verification_deadline_at_end:
            deadline, source = rec.verification_deadline_at_end, "verification"
        elif plan_target is not None:
            deadline, source = plan_target, "plan"
    elif status_end in RESPONSE_STATUSES and rec.report.response_deadline:
        deadline, source = rec.report.response_deadline, "response"

    overdue = is_overdue_on(status_end, deadline, as_of_date)
    # G3: the deadline the department was last held to (audit-set after a
    # return, else the plan), the same as `apps.workflow.overdue`.
    held = (
        rec.verification_deadline_at_end
        if rec.verification_decision_at_end in RETURNED_WORK_DECISIONS and rec.verification_deadline_at_end
        else plan_target
    )
    in_review = status_end in AUDIT_QUEUE_STATUSES or status_end in COUNCIL_QUEUE_STATUSES
    return {
        "status": status_end,
        "status_at_start": status_start,
        "open_at_start": bool(status_start) and status_start not in (S.CLOSED, S.DRAFT),
        "issued_at": issued_at,
        "issued_in_period": issued_at >= period_start_at,
        "closed_at": closed_at,
        "closed_in_period": closed_at is not None and closed_at >= period_start_at,
        "resolution": rec.resolution if status_end == S.CLOSED else "",
        "plan_target": plan_target,
        "deadline": deadline,
        "deadline_source": source,
        "overdue": overdue,
        "days_overdue": days_overdue(status_end, deadline, as_of_date),
        "became_overdue": bool(overdue and deadline >= period_start_date),
        "response_overdue": bool(status_end in RESPONSE_STATUSES and deadline and deadline < as_of_date),
        # Waiting on audit/council past the plan date: shown separately,
        # never counted as department delay (W2).
        "late_in_review": is_late_in_review_on(status_end, held, as_of_date),
        "history_incomplete": legacy,
        "reconstructed": sorted(reconstructed),
    }
