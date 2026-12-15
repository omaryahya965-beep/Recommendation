"""The one definition of "overdue" (QA round 3, D28).

A case is overdue on a given day when the department owns the next action
(W2: `DEPARTMENT_DEADLINE_STATUSES`) and the binding deadline (W1: the plan
target date, replaced by the audit-set deadline after a partial/insufficient
verification) is before that day. Waiting on audit or the council is never
department delay.

Every consumer uses these helpers: the dashboards, analytics, the register
filters, follow-up reports (as of the period end), reminders, notifications
and the AI assistant. None of them compares dates on its own.

* `is_overdue_on(status, deadline, on_date)` and `days_overdue(...)` for one
  case whose status and deadline are already known (current or as of a
  past moment);
* `overdue_q(today)` for a queryset annotated by `annotate_workflow`;
* `overdue_queryset(qs, today)` and `overdue_count(qs, today)` for anything
  else.

Review G3 (finding 9): the two neighbours of "overdue" follow the same
deadlines.

* approaching: the department owns the next action and the binding deadline
  is within `APPROACHING_DAYS` (`approaching_q`, `approaching_queryset`);
* late in review: the case waits on audit or the council and the deadline the
  department was held to (`held_deadline`: the audit-set deadline after a
  partial/insufficient verification, else the plan date) has passed
  (`late_in_review_q`, `is_late_in_review_on`). Shown separately, never
  department delay.
"""
from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from apps.audits.models import DEPARTMENT_DEADLINE_STATUSES


def is_overdue_on(status, deadline, on_date) -> bool:
    return bool(status in DEPARTMENT_DEADLINE_STATUSES and deadline and deadline < on_date)


def days_overdue(status, deadline, on_date) -> int:
    """Whole days past the binding deadline, 0 when not overdue. The server is
    the only place this is computed; the assistant copies it."""
    return (on_date - deadline).days if is_overdue_on(status, deadline, on_date) else 0


def overdue_q(today=None) -> Q:
    """Department overdue, for an `annotate_workflow` queryset."""
    today = today or timezone.localdate()
    return Q(status__in=DEPARTMENT_DEADLINE_STATUSES, binding_deadline__lt=today)


def overdue_queryset(queryset, today=None):
    from apps.workflow.presentation import annotate_workflow

    return annotate_workflow(queryset).filter(overdue_q(today))


def overdue_count(queryset, today=None) -> int:
    return overdue_queryset(queryset, today).count()


APPROACHING_DAYS = 14


def approaching_q(today=None, days=APPROACHING_DAYS) -> Q:
    """Not yet overdue, binding deadline within `days`, for an
    `annotate_workflow` queryset."""
    from datetime import timedelta

    today = today or timezone.localdate()
    return Q(
        status__in=DEPARTMENT_DEADLINE_STATUSES,
        binding_deadline__gte=today,
        binding_deadline__lte=today + timedelta(days=days),
    )


def approaching_queryset(queryset, today=None, days=APPROACHING_DAYS):
    from apps.workflow.presentation import annotate_workflow

    return annotate_workflow(queryset).filter(approaching_q(today, days))


def _review_statuses():
    from apps.workflow.presentation import AUDIT_QUEUE_STATUSES, COUNCIL_QUEUE_STATUSES

    return tuple(AUDIT_QUEUE_STATUSES) + tuple(COUNCIL_QUEUE_STATUSES)


def is_late_in_review_on(status, held, on_date) -> bool:
    return bool(status in _review_statuses() and held and held < on_date)


def late_in_review_q(today=None) -> Q:
    """Waiting on audit/council past the held deadline, for an
    `annotate_workflow` queryset."""
    today = today or timezone.localdate()
    return Q(status__in=_review_statuses(), held_deadline__lt=today)
