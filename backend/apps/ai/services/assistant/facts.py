"""Facts the assistant may state, computed by the server (QA round 3, D17).

Nothing here is model output. The status glossary is generated from the
workflow enums (`presentation.STATUS_LABELS`, `NEXT_ROLE`, the stages), the
figures come from the shared definitions (overdue: `apps.workflow.overdue`;
who acts: `presentation.next_role`), and every list is scoped exactly like the
register (`scope_recommendations` / `scope_reports`).

Used by the deterministic answers (`deterministic.py`), the per-role context
given to the model, the answer validator and `ai_eval`.
"""
from __future__ import annotations

from django.db.models import Count, Q
from django.utils import timezone

from apps.accounts.models import User
from apps.audits.finding import case_title
from apps.audits.models import AuditReport, Recommendation
from apps.core.permissions import scope_reports
from apps.core.refs import record_code
from apps.workflow import presentation
from apps.workflow.models import ActionPlan, ApprovalRecord
from apps.workflow.overdue import overdue_queryset

S = Recommendation.Status
R = User.Role
RS = AuditReport.Status

ROLE_LABELS = {
    R.AUDIT: {"ar": "الرقابة الداخلية", "en": "Internal Audit"},
    R.COUNCIL: {"ar": "المجلس البلدي", "en": "the Municipal Council"},
    R.DEPARTMENT_HEAD: {"ar": "رئيس الدائرة", "en": "the department head"},
    R.EMPLOYEE: {"ar": "الموظف المسؤول", "en": "the responsible employee"},
}

REPORT_STATUS_LABELS = {
    RS.DRAFT: {"ar": "مسودة", "en": "Draft"},
    RS.PENDING_RESPONSE: {"ar": "بانتظار رد الدائرة", "en": "Awaiting the department's response"},
    RS.UNDER_REVIEW: {"ar": "قيد مراجعة الرقابة", "en": "Under audit review"},
    RS.PENDING_COUNCIL: {"ar": "بانتظار مصادقة المجلس", "en": "Awaiting council ratification"},
    RS.RATIFIED: {"ar": "مصادق عليه", "en": "Ratified"},
}

RISK_LABELS = {
    Recommendation.RiskLevel.HIGH: {"ar": "عالية", "en": "high"},
    Recommendation.RiskLevel.MEDIUM: {"ar": "متوسطة", "en": "medium"},
    Recommendation.RiskLevel.LOW: {"ar": "منخفضة", "en": "low"},
}

# Cases listed one by one in the model's context; beyond this the context
# says how many are left out and the tools serve the rest.
CATALOGUE_LIMIT = 60

PLAN_STATUS_LABELS = {
    ActionPlan.Status.SUBMITTED: {"ar": "بانتظار المراجعة", "en": "awaiting review"},
    ActionPlan.Status.APPROVED: {"ar": "معتمدة", "en": "approved"},
    ActionPlan.Status.REVISION_REQUIRED: {"ar": "مطلوب تعديلها", "en": "returned for revision"},
}


def role_label(role, lang) -> str:
    return (ROLE_LABELS.get(role) or {}).get(lang, "")


def status_text(status, lang, resolution="") -> str:
    return presentation.status_label(status, resolution, lang)


def stage_text(status, lang) -> str:
    stage = presentation.stage_of(status)
    return next((item[lang] for item in presentation.STAGES if item["id"] == stage), stage)


def glossary(lang) -> list[dict]:
    """Every status: what it means (label, stage) and WHO acts next."""
    rows = []
    for status in S.values:
        role = presentation.NEXT_ROLE.get(status)
        rows.append({
            "status": status,
            "label": status_text(status, lang),
            "stage": stage_text(status, lang),
            "who_acts": role_label(role, lang) if role else ("لا أحد — مغلقة" if lang == "ar" else "nobody — closed"),
        })
    return rows


def glossary_text(lang) -> str:
    note = (
        "ملاحظة: «بانتظار مصادقة المجلس» تعني أن التقرير لم يُصادق بعد؛ وما دام التقرير قيد مراجعة الرقابة فالرقابة هي من تتصرف. "
        "«بانتظار قرار المجلس بالإغلاق» حالة مختلفة: التوصية نُفّذت وتحققت الرقابة منها وأُحيلت للإغلاق."
        if lang == "ar" else
        "Note: \"Awaiting council ratification\" means the report is not ratified yet; while the report is under audit review, "
        "Internal Audit acts. \"Awaiting the council's closure decision\" is different: the work was verified and referred for closure."
    )
    lines = [f"- {row['label']} | {row['stage']} | {row['who_acts']}" for row in glossary(lang)]
    return "\n".join(lines + [note])


# ---------------------------------------------------------------------------
# Scoped querysets (the register's scope)
# ---------------------------------------------------------------------------
def cases(user):
    from .tools import _qs

    return _qs(user)


def issued(user):
    from .tools import _issued

    return _issued(user)


def reports(user):
    return scope_reports(AuditReport.objects.select_related("department"), user)


def title_of(rec) -> str:
    return case_title(rec.text, 120)


def responsible_name(rec):
    plan = presentation._plan(rec)
    if plan is None or not plan.responsible_employee_id:
        return None
    person = plan.responsible_employee
    return person.full_name_ar or person.username


def who_acts(rec, lang) -> str:
    role = presentation.next_role(rec)
    if role is None:
        return ""
    text = role_label(role, lang)
    if role == R.EMPLOYEE:
        name = responsible_name(rec)
        if name:
            text = f"{text} ({name})"
    return text


def council_decisions(rec):
    """[(approval, outcome)] of council closure decisions, oldest first."""
    return [
        (record, presentation.approval_outcome(record, rec))
        for record in sorted(rec.approvals.all(), key=lambda item: (item.created_at, item.pk))
        if record.approval_type == ApprovalRecord.ApprovalType.CLOSURE_COUNCIL
    ]


def _with_council_decisions(qs):
    return qs.annotate(
        council_decisions_n=Count(
            "approvals", filter=Q(approvals__approval_type=ApprovalRecord.ApprovalType.CLOSURE_COUNCIL), distinct=True
        )
    ).filter(council_decisions_n__gt=0)


def reopened_by_council_qs(user):
    """Cases the council ever reopened. Closing is terminal and only the
    latest decision of a closed case closed it (`approval_outcome`), so: an
    open case with a decision, or a closed case with more than one (G4: in
    the database, not a Python walk over every case)."""
    return _with_council_decisions(issued(user)).filter(~Q(status=S.CLOSED) | Q(council_decisions_n__gt=1))


def closed_by_council_qs(user):
    """Cases the council closed with a closure decision."""
    return _with_council_decisions(issued(user)).filter(status=S.CLOSED)


def reopened_by_council(user):
    return list(reopened_by_council_qs(user).prefetch_related("approvals__approved_by").order_by("id"))


def closed_by_council(user):
    return list(closed_by_council_qs(user).prefetch_related("approvals").order_by("id"))


def reopen_reason(rec):
    """(note, date) of the latest council reopen, or (None, None)."""
    reopens = [(record, outcome) for record, outcome in council_decisions(rec) if outcome == "reopened"]
    if not reopens:
        return None, None
    record = reopens[-1][0]
    return record.notes, timezone.localtime(record.created_at).date()


def aggregates(user) -> dict:
    """The figures an answer may state, from the shared definitions."""
    today = timezone.localdate()
    base = issued(user)
    totals = base.aggregate(
        total=Count("id"),
        closed=Count("id", filter=Q(status=S.CLOSED)),
        high_risk_open=Count("id", filter=Q(risk_level="high") & ~Q(status=S.CLOSED)),
    )
    totals["open"] = totals["total"] - totals["closed"]
    totals["overdue"] = overdue_queryset(base, today).count()
    totals["by_status"] = dict(base.values_list("status").annotate(c=Count("id")))
    totals["awaiting_closure_decision"] = totals["by_status"].get(S.PENDING_CLOSURE_COUNCIL, 0)
    totals["returned_insufficient"] = totals["by_status"].get(S.RETURNED_INSUFFICIENT, 0)
    totals["reopened_now"] = totals["by_status"].get(S.REOPENED, 0)
    totals["approved_plans"] = ActionPlan.objects.filter(
        recommendation__in=base, status=ActionPlan.Status.APPROVED
    ).count()
    report_rows = reports(user)
    totals["reports_total"] = report_rows.count()
    # G3: an employee's reports are joined through their cases; count each once.
    totals["reports_by_status"] = dict(
        report_rows.order_by().values_list("status").annotate(c=Count("id", distinct=True))
    )
    totals["reports_ratified"] = totals["reports_by_status"].get(RS.RATIFIED, 0)
    totals["reports_awaiting_ratification"] = totals["reports_by_status"].get(RS.PENDING_COUNCIL, 0)
    # Everything the user can see, audit drafts included ("how many
    # recommendations are there?"); `total` stays the dashboards' issued figure.
    totals["all_recommendations"] = cases(user).count()
    if user.role == R.AUDIT:
        totals["draft_recommendations"] = cases(user).filter(status=S.DRAFT).count()
        totals["draft_reports"] = totals["reports_by_status"].get(RS.DRAFT, 0)
    totals["reopened_by_council"] = reopened_by_council_qs(user).count()
    totals["closed_by_council"] = closed_by_council_qs(user).count()
    return totals


def case_line(rec, lang, extra="") -> dict:
    return {
        "reference": record_code(rec.id),
        "title": title_of(rec),
        "status": status_text(rec.status, lang, rec.resolution),
        "who_acts": who_acts(rec, lang),
        "department": rec.report.department.name,
        "extra": extra,
    }


def risk_text(level, lang) -> str:
    return (RISK_LABELS.get(level) or {}).get(lang, level)


def catalogue_entry(rec, lang) -> dict:
    """One case as the assistant may describe it: labels only, server facts.
    `rec` comes from `cases(user)` (annotated with the binding deadline)."""
    state = presentation.facts(rec)
    deadline = state.get("deadline")
    return {
        "reference": record_code(rec.id),
        "title": title_of(rec),
        "status": status_text(rec.status, lang, rec.resolution),
        "stage": stage_text(rec.status, lang),
        "department": rec.report.department.name,
        "risk": risk_text(rec.risk_level, lang),
        "report": f"{record_code(rec.report_id, 'RPT')} {rec.report.title}",
        "who_acts": who_acts(rec, lang) or None,
        "responsible_employee": responsible_name(rec),
        "binding_deadline": deadline.isoformat() if deadline else None,
        "days_overdue": state["days_overdue"] if state.get("is_overdue") else None,
    }


def catalogue(user, lang, limit=CATALOGUE_LIMIT) -> list[dict]:
    """Every case in the user's scope, newest first, up to `limit`."""
    rows = cases(user).select_related("report__department").order_by("-id")[:limit]
    return [catalogue_entry(rec, lang) for rec in rows]


def stage_counts(qs, lang) -> list[tuple[str, int]]:
    """(stage label, count) in workflow order, stages with cases only."""
    by_status = dict(qs.order_by().values_list("status").annotate(c=Count("id")))
    counts: dict[str, int] = {}
    for status, n in by_status.items():
        stage = presentation.stage_of(status)
        counts[stage] = counts.get(stage, 0) + n
    return [(item[lang], counts[item["id"]]) for item in presentation.STAGES if counts.get(item["id"])]


def department_rows(user) -> list[dict]:
    """Per visible department: cases (drafts included for audit), open, overdue."""
    from apps.organizations.models import Department

    today = timezone.localdate()
    departments = Department.objects.filter(municipality=user.municipality).order_by("name")
    if user.role in (R.DEPARTMENT_HEAD, R.EMPLOYEE):
        departments = departments.filter(pk=user.department_id)
    visible = cases(user)
    totals = dict(visible.order_by().values_list("report__department").annotate(c=Count("id")))
    opened = dict(
        visible.exclude(status__in=(S.CLOSED, S.DRAFT)).order_by().values_list("report__department").annotate(c=Count("id"))
    )
    late = dict(
        overdue_queryset(issued(user), today).order_by().values_list("report__department").annotate(c=Count("id"))
    )
    return [
        {"name": d.name, "recommendations": totals.get(d.id, 0), "open": opened.get(d.id, 0), "overdue": late.get(d.id, 0)}
        for d in departments
    ]


def role_context(user, lang, agg=None) -> dict:
    """The structured per-role context given to the model. Labels only, never
    raw status codes. `agg`: the message's aggregates (G4), else computed."""
    agg = agg if agg is not None else aggregates(user)
    ctx = {
        "role": role_label(user.role, lang),
        "municipality": user.municipality.name if user.municipality_id else None,
        "department": user.department.name if user.department_id else None,
        "counts": {k: v for k, v in agg.items() if not isinstance(v, dict)},
        "recommendations_by_status": {status_text(k, lang): v for k, v in agg["by_status"].items()},
        "reports_by_status": {REPORT_STATUS_LABELS[k][lang]: v for k, v in agg["reports_by_status"].items()},
        "counts_note": (
            "all_recommendations = كل التوصيات ضمن صلاحيات المستخدم (بما فيها مسودات الرقابة)؛ "
            "total = التوصيات الصادرة للدوائر فقط (بدون المسودات)، وهو رقم لوحات المتابعة."
            if lang == "ar" else
            "all_recommendations = every recommendation within the user's access (audit drafts included); "
            "total = issued recommendations only (no drafts), the dashboards' figure."
        ),
        "recommendations_by_stage": dict(stage_counts(cases(user), lang)),
        "departments": department_rows(user),
        # Every case the user can see (newest first): titles, labels and
        # deadlines exactly as stored, for lists and questions about them.
        "recommendations": catalogue(user, lang),
    }
    if agg.get("all_recommendations", 0) > CATALOGUE_LIMIT:
        ctx["recommendations_note"] = (
            f"تُعرض أحدث {CATALOGUE_LIMIT} توصية من {agg['all_recommendations']}؛ استخدم الأدوات للبقية."
            if lang == "ar" else
            f"The newest {CATALOGUE_LIMIT} of {agg['all_recommendations']} are listed; use the tools for the rest."
        )
    if user.role in (R.COUNCIL, R.AUDIT):
        ctx["reports"] = [
            {
                "reference": record_code(report.id, "RPT"),
                "title": report.title,
                "status": REPORT_STATUS_LABELS[report.status][lang],
                "ratified_on": (
                    timezone.localtime(report.council_approval_date).date().isoformat()
                    if report.council_approval_date else None
                ),
            }
            for report in reports(user).order_by("-id")[:20]
        ]
        ctx["council_decisions"] = []
        for rec in issued(user).filter(
            approvals__approval_type=ApprovalRecord.ApprovalType.CLOSURE_COUNCIL
        ).distinct().prefetch_related("approvals").order_by("-id")[:20]:
            for record, outcome in council_decisions(rec):
                ctx["council_decisions"].append({
                    "reference": record_code(rec.id),
                    "decision": ("أُغلقت" if outcome == "closed" else "أُعيد فتحها") if lang == "ar"
                    else ("closed" if outcome == "closed" else "reopened"),
                    "on": timezone.localtime(record.created_at).date().isoformat(),
                    "reason": record.notes,
                })
    if user.role in (R.DEPARTMENT_HEAD, R.AUDIT):
        ctx["plans"] = [
            {
                "reference": record_code(rec.id),
                "responsible_employee": responsible_name(rec),
                "plan": PLAN_STATUS_LABELS.get(rec.action_plan.status, {}).get(lang),
                "target_date": str(rec.action_plan.target_date),
            }
            for rec in issued(user).filter(action_plan__isnull=False).order_by("-id")[:25]
        ]
    if user.role == R.AUDIT:
        ctx["returns"] = [
            case_line(rec, lang)["reference"]
            for rec in issued(user).filter(status__in=presentation.RETURNED_STATUSES).order_by("id")[:25]
        ]
    return ctx
