"""Replace a municipality's operational data with a coherent presentation set.

    python manage.py seed_presentation            # dry run: what would go, what stays
    python manage.py seed_presentation --apply    # reset + seed in ONE transaction

Keeps: users and passwords, roles, departments, the municipality, workflow
policy, reminder rules, sessions and tokens, the Django admin log, and the
audit-trail entries that record configuration changes.

Removes, for the municipality only: audit reports and recommendations with
everything hanging off them (responses, approvals, action plans and steps,
evidence records, verifications, reminder dispatches), notifications,
follow-up reports, AI analyses/jobs/conversations, the audit-trail entries
of those records, reminder-run history, and the database cache (so no
statistic is served from before the reset). Files already in storage are
not deleted: a database backup taken before the reset stays restorable.

Then seeds seven reports and 25 recommendations that cover all ten workflow
stages, both departments and every "returned" status. Every case is driven
through the workflow services, so trail, approvals and notifications are the
ones real use would write; a simulated clock dates each step, so queue ages,
deadlines and monthly charts read like a year of real work. Re-running
replaces the set: nothing is ever duplicated.

Evidence files: by default the PDFs in demo_assets/ are uploaded through the
configured storage. Where this process has no storage credentials (Vercel
keeps them write-only), upload them first through the live API's signed
direct-upload flow as each responsible employee, and pass the resulting
keys with --evidence-keys (JSON: file name -> {"stored_name", "username"}).
The keys are attached through the same service as a browser upload; only
the ownership check is answered from that manifest instead of Cloudinary's
Admin API.

Requires the users created by `seed_demo` and refuses to run when the
municipality holds reports by, or business users other than, those demo
accounts: such data may be genuine. Users, departments and reminder rules
are never created or changed here.
"""
from __future__ import annotations

import inspect
import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import caches
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.presentation_evidence import DOCUMENTS
from apps.ai.models import AIAnalysis, AIConversation, AIJob
from apps.audits.models import AuditReport, Recommendation
from apps.core.models import AuditTrail, log_action
from apps.followup.models import FollowUpReport
from apps.notifications.models import Notification, ReminderDispatch, ReminderRun
from apps.organizations.models import Department, Municipality, WorkflowPolicy
from apps.workflow import services
from apps.workflow.models import ActionPlan, ActionStep, Evidence

MUNICIPALITY = "بلدية البيرة"
FINANCE = "الدائرة المالية"
ENGINEERING = "دائرة الهندسة"
ASSETS = Path(__file__).resolve().parents[2] / "demo_assets"

# username -> (role, department or None)
DEMO_USERS = {
    "audit1": (User.Role.AUDIT, None),
    "council1": (User.Role.COUNCIL, None),
    "head_finance": (User.Role.DEPARTMENT_HEAD, FINANCE),
    "head_eng": (User.Role.DEPARTMENT_HEAD, ENGINEERING),
    "emp_finance1": (User.Role.EMPLOYEE, FINANCE),
    "emp_finance2": (User.Role.EMPLOYEE, FINANCE),
    "emp_eng1": (User.Role.EMPLOYEE, ENGINEERING),
}

# Trail entries that record configuration, not case work: kept by the reset.
CONFIG_ACTIONS = (
    "workflow_policy_updated",
    "reminder_rule_created",
    "reminder_rule_updated",
    "reminder_rule_deleted",
)

# Notifications older than this are marked read, as their recipients would have.
READ_AFTER_DAYS = 7

S = Recommendation.Status


def finding(title, condition, criteria, effect, statement, success, evidence):
    """Recommendation text in the composer's labelled-section format
    (frontend/lib/finding.ts), so the workspace shows each section."""
    sections = (
        ("العنوان", title),
        ("الوضع القائم", condition),
        ("المعيار", criteria),
        ("الأثر", effect),
        ("التوصية", statement),
        ("مؤشر النجاح", success),
        ("الأدلة المتوقعة", evidence),
    )
    return "\n\n".join(f"{heading}:\n{value}" for heading, value in sections if value)


def step_text(description, result, evidence):
    """ActionStep.comments in the plan builder's format (frontend/lib/planStep.ts)."""
    parts = (("الوصف", description), ("المخرج المتوقع", result), ("الدليل المطلوب", evidence))
    return "\n\n".join(f"{heading}:\n{value}" for heading, value in parts if value)


# ---------------------------------------------------------------------------
# Safety checks and the reset
# ---------------------------------------------------------------------------

def load_context(name):
    municipality = Municipality.objects.filter(name=name).first()
    if municipality is None:
        raise CommandError(f"Municipality '{name}' does not exist.")
    departments = {
        d.name: d for d in Department.objects.filter(municipality=municipality, name__in=(FINANCE, ENGINEERING))
    }
    missing = {FINANCE, ENGINEERING} - set(departments)
    if missing:
        raise CommandError(f"Missing departments: {', '.join(sorted(missing))}.")
    users = {}
    for username, (role, dept) in DEMO_USERS.items():
        user = User.objects.filter(username=username, municipality=municipality).first()
        if user is None:
            raise CommandError(f"User '{username}' is missing (run seed_demo on a fresh database).")
        expected_dept = departments[dept].id if dept else None
        if user.role != role or user.department_id != expected_dept:
            raise CommandError(f"User '{username}' does not have the expected role/department.")
        users[username] = user
    return municipality, departments, users


def genuine_data_blockers(municipality):
    """Reasons to believe the municipality holds real records."""
    blockers = []
    others = User.objects.filter(municipality=municipality).exclude(username__in=DEMO_USERS)
    if others.exists():
        blockers.append(
            "business users other than the demo accounts: "
            + ", ".join(others.values_list("username", flat=True)[:10])
        )
    foreign = AuditReport.objects.filter(municipality=municipality).exclude(
        created_by__username__in=DEMO_USERS
    )
    if foreign.exists():
        blockers.append(f"{foreign.count()} report(s) created by non-demo users")
    policy = WorkflowPolicy.objects.filter(municipality=municipality).first()
    if policy and policy.require_plan_with_response:
        blockers.append("the workflow policy requires plans with responses; this seed assumes the default flow")
    return blockers


def reset_querysets(municipality):
    reports = AuditReport.objects.filter(municipality=municipality)
    recs = Recommendation.objects.filter(report__municipality=municipality)
    users = User.objects.filter(municipality=municipality)
    trail = AuditTrail.objects.filter(
        Q(recommendation__in=recs)
        | Q(report__in=reports)
        # Rows whose case was deleted earlier lost the link (SET_NULL).
        | (Q(recommendation__isnull=True, report__isnull=True, user__in=users) & ~Q(action__in=CONFIG_ACTIONS))
    )
    sets = {
        "audit trail entries (case/report activity)": trail,
        "notifications": Notification.objects.filter(Q(user__in=users) | Q(recommendation__in=recs) | Q(report__in=reports)),
        "reminder dispatches": ReminderDispatch.objects.filter(recommendation__in=recs),
        "follow-up reports": FollowUpReport.objects.filter(municipality=municipality),
        "AI analyses": AIAnalysis.objects.filter(municipality=municipality),
        "AI jobs": AIJob.objects.filter(created_by__in=users),
        "AI conversations (with their messages)": AIConversation.objects.filter(municipality=municipality),
        "evidence records": Evidence.objects.filter(recommendation__in=recs),
        "action plans": ActionPlan.objects.filter(recommendation__in=recs),
        "action steps": ActionStep.objects.filter(plan__recommendation__in=recs),
        "recommendations": recs,
        "audit reports": reports,
    }
    # Reminder runs are global; clear them only when this is the only tenant.
    if Municipality.objects.count() == 1:
        sets["reminder runs"] = ReminderRun.objects.all()
    return sets


def reset(municipality):
    sets = reset_querysets(municipality)
    counts = {label: qs.count() for label, qs in sets.items()}
    # Order matters: trail rows first (deleting cases would only null their links),
    # then rows that do not cascade from reports, then the reports themselves,
    # which cascade to recommendations and every workflow record.
    for label in (
        "audit trail entries (case/report activity)", "notifications", "reminder dispatches",
        "follow-up reports", "AI analyses", "AI jobs", "AI conversations (with their messages)",
        "reminder runs", "audit reports",
    ):
        if label in sets:
            sets[label].delete()
    clear_caches()
    return counts


def clear_caches():
    """Every configured cache: dashboards and analytics cache their figures."""
    for alias in settings.CACHES:
        caches[alias].clear()


def preserved_counts(municipality):
    users = User.objects.filter(municipality=municipality)
    return {
        "users (municipality)": users.count(),
        "superusers": User.objects.filter(is_superuser=True).count(),
        "departments": Department.objects.filter(municipality=municipality).count(),
        "workflow policy": WorkflowPolicy.objects.filter(municipality=municipality).count(),
        "reminder rules": municipality.reminder_rules.count(),
        "configuration trail entries": AuditTrail.objects.filter(action__in=CONFIG_ACTIONS).count(),
    }


# ---------------------------------------------------------------------------
# Simulated clock
# ---------------------------------------------------------------------------

class Clock:
    """Stands in for django.utils.timezone.now while a case is driven, so
    auto_now/auto_now_add fields, deadlines checks and notifications all see
    the date the step "happened". Each read advances a few seconds to keep
    entries of one sitting in order."""

    def __init__(self, real_now):
        self.real_now = real_now
        self.current = None
        self.tz = ZoneInfo(settings.TIME_ZONE)

    def set(self, stamp):
        value = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=self.tz)
        if value > self.real_now():
            raise CommandError(f"Scenario date {stamp} is in the future.")
        self.current = value

    def now(self):
        if self.current is None:
            return self.real_now()
        value = self.current
        self.current += timedelta(seconds=5)
        return value


# ---------------------------------------------------------------------------
# Scenario helpers
# ---------------------------------------------------------------------------

class Scenario:
    def __init__(self, municipality, departments, users, clock, evidence_keys=None):
        self.evidence_keys = evidence_keys
        self.m = municipality
        self.dept = departments
        self.u = users
        self.clock = clock
        self.audit = users["audit1"]
        self.council = users["council1"]
        self.heads = {FINANCE: users["head_finance"], ENGINEERING: users["head_eng"]}
        self.verify_takes_criteria = "criteria" in inspect.signature(services.verify).parameters
        self.reports = []

    def at(self, stamp):
        self.clock.set(stamp)

    # Reports and findings -------------------------------------------------
    def report(self, stamp, dept, title, engagement="assurance", deadline=None):
        self.at(stamp)
        report = AuditReport.objects.create(
            municipality=self.m,
            department=self.dept[dept],
            title=title,
            engagement_type=engagement,
            created_by=self.audit,
            response_deadline=date.fromisoformat(deadline) if deadline else None,
        )
        log_action(self.audit, "report_created", report=report, title=report.title)
        self.reports.append(report)
        return report

    def rec(self, stamp, report, risk, priority, root_cause, **sections):
        self.at(stamp)
        rec = Recommendation.objects.create(
            report=report,
            text=finding(**sections),
            root_cause=root_cause,
            risk_level=risk,
            priority_score=priority,
        )
        log_action(
            self.audit, "recommendation_created",
            recommendation=rec, report=report, text=rec.text[:200],
        )
        try:  # as the API does: advisory, never fatal
            from apps.ai_similarity.service import flag_if_recurring

            flag_if_recurring(rec, user=self.audit)
        except Exception:  # noqa: BLE001
            pass
        return rec

    def head(self, rec):
        return self.heads[rec.report.department.name]

    @staticmethod
    def fresh(obj):
        obj.refresh_from_db()
        return obj

    # Report-level steps ---------------------------------------------------
    def send(self, stamp, report):
        self.at(stamp)
        services.submit_report_to_department(self.fresh(report), self.audit)

    def to_council(self, stamp, report):
        self.at(stamp)
        services.submit_report_to_council(self.fresh(report), self.audit)

    def ratify(self, stamp, report, notes):
        self.at(stamp)
        services.ratify_report(self.fresh(report), self.council, notes=notes)

    # Response -------------------------------------------------------------
    def respond(self, stamp, rec, justification, agree=True):
        self.at(stamp)
        services.submit_response(
            self.fresh(rec), self.head(rec),
            decision="agree" if agree else "disagree", justification=justification,
        )

    def accept(self, stamp, rec, notes):
        self.at(stamp)
        services.review_response(self.fresh(rec), self.audit, accept=True, notes=notes)

    def return_response(self, stamp, rec, notes):
        self.at(stamp)
        services.review_response(self.fresh(rec), self.audit, accept=False, notes=notes)

    # Plan -----------------------------------------------------------------
    def plan(self, stamp, rec, employee, target, notes, steps):
        self.at(stamp)
        services.submit_action_plan(self.fresh(rec), self.head(rec), {
            "responsible_employee": self.u[employee],
            "target_date": date.fromisoformat(target),
            "notes": notes,
            "steps": [
                {
                    "title": title,
                    "order": index,
                    "comments": step_text(description, result, proof),
                    **({"depends_on_index": index - 1} if index else {}),
                }
                for index, (title, description, result, proof) in enumerate(steps)
            ],
        })

    def approve_plan(self, stamp, rec, notes):
        self.at(stamp)
        services.review_action_plan(self.fresh(rec), self.audit, approve=True, notes=notes)

    def revise_plan(self, stamp, rec, notes):
        self.at(stamp)
        services.review_action_plan(self.fresh(rec), self.audit, approve=False, notes=notes)

    # Execution ------------------------------------------------------------
    def _step(self, rec, index):
        return rec.action_plan.steps.order_by("order", "id")[index]

    def progress(self, stamp, rec, index, percent=None, done=False):
        self.at(stamp)
        rec = self.fresh(rec)
        services.update_step_progress(
            rec, self._step(rec, index), rec.action_plan.responsible_employee,
            progress_percent=percent, is_done=True if done else None,
        )

    def evidence(self, stamp, rec, index, name, notes):
        self.at(stamp)
        rec = self.fresh(rec)
        DOCUMENTS[name]  # unknown names fail loudly
        employee = rec.action_plan.responsible_employee
        step = self._step(rec, index) if index is not None else None
        if self.evidence_keys is None:
            upload = SimpleUploadedFile(name, (ASSETS / name).read_bytes(), content_type="application/pdf")
            services.add_evidence(rec, employee, file=upload, step=step, notes=notes)
            return
        entry = self.evidence_keys[name]
        if entry["username"] != employee.username:
            raise CommandError(f"{name} was uploaded by {entry['username']}, not the assignee {employee.username}.")

        def claim(stored_name, *, purpose, user):
            # The manifest proves this user uploaded this key via a signed upload.
            if purpose != "evidence" or stored_name != entry["stored_name"] or user.username != entry["username"]:
                raise CommandError(f"Unexpected evidence claim: {stored_name}")
            return stored_name

        with mock.patch("apps.workflow.services.execution.claim_uploaded_file", claim):
            services.add_evidence(rec, employee, stored_name=entry["stored_name"], step=step, notes=notes)

    def implemented(self, stamp, rec):
        self.at(stamp)
        rec = self.fresh(rec)
        services.mark_implemented(rec, rec.action_plan.responsible_employee)

    def head_review(self, stamp, rec, notes, accept=True):
        self.at(stamp)
        services.review_implementation(self.fresh(rec), self.head(rec), accept=accept, notes=notes)

    # Verification and closure ---------------------------------------------
    def verify(self, stamp, rec, decision, notes, **structured):
        self.at(stamp)
        kwargs = dict(structured)
        if "action_deadline" in kwargs:
            kwargs["action_deadline"] = date.fromisoformat(kwargs["action_deadline"])
        if self.verify_takes_criteria and decision == "sufficient":
            from apps.workflow.criteria import CRITERIA

            kwargs["criteria"] = {key: "yes" for key in CRITERIA}
        services.verify(self.fresh(rec), self.audit, decision=decision, notes=notes, **kwargs)

    def closure(self, stamp, rec, notes):
        self.at(stamp)
        services.submit_for_closure(self.fresh(rec), self.audit, notes=notes)

    def council_decision(self, stamp, rec, notes, accept=True):
        self.at(stamp)
        services.council_closure(self.fresh(rec), self.council, accept=accept, notes=notes)

    def full_closure(self, rec, implemented, head, verified, sent, closed):
        """Implementation already uploaded -> closed by the council."""
        self.implemented(implemented, rec)
        self.head_review(head, rec, "راجعت الدائرة التنفيذ والأدلة وهي مكتملة.")
        self.verify(verified, rec, "sufficient", "الأدلة كافية وتثبت تنفيذ التوصية بالكامل.")
        self.closure(sent, rec, "ملف الإغلاق مكتمل ويُرفع للمجلس.")
        self.council_decision(closed, rec, "يوافق المجلس على إغلاق التوصية.")


# ---------------------------------------------------------------------------
# The presentation set
# ---------------------------------------------------------------------------

def seed(sc: Scenario):  # noqa: PLR0915 - one readable timeline
    # 1. Payroll audit 2025 (Finance): fully implemented and closed. --------
    r0 = sc.report("2026-01-12 09:30", FINANCE, "تقرير تدقيق الرواتب والأجور لعام 2025", deadline="2026-02-01")
    p1 = sc.rec("2026-01-12 10:00", r0, "high", 85, "غياب إجراء مكتوب لاعتماد كشف الرواتب قبل الصرف",
        title="ضبط إجراءات اعتماد كشوف الرواتب الشهرية",
        condition="تُعتمد كشوف الرواتب الشهرية بتوقيع واحد من معدّ الكشف دون مراجعة مستقلة، ولا تُرفق مطابقة مع كشف الشهر السابق.",
        criteria="نظام الشؤون المالية للهيئات المحلية الذي يشترط الفصل بين الإعداد والتدقيق والاعتماد في عمليات الصرف.",
        effect="احتمال صرف رواتب أو علاوات غير مستحقة دون اكتشافها في الوقت المناسب.",
        statement="اعتماد نموذج موحد لكشف الرواتب يتضمن ثلاث مراحل توقيع (الإعداد، التدقيق، الاعتماد) مع مطابقة شهرية للفروقات.",
        success="اعتماد جميع كشوف الرواتب بثلاثة توقيعات ومطابقة موثقة لمدة شهرين متتاليين على الأقل.",
        evidence="نسخة من النموذج المعتمد وكشفا رواتب لشهرين متتاليين مع المطابقة.")
    p2 = sc.rec("2026-01-12 10:20", r0, "medium", 60, "عدم تحديث ملفات الموظفين بصورة دورية",
        title="تحديث ملفات الموظفين ومطابقتها مع كشوف الرواتب",
        condition="تبين وجود 17 ملف موظف ينقصها قرار التعيين أو قرارات العلاوات التي يُصرف بموجبها الراتب.",
        criteria="تعليمات شؤون الموظفين التي توجب توثيق كل عنصر من عناصر الراتب بقرار مؤرشف في ملف الموظف.",
        effect="صعوبة إثبات استحقاق بعض العلاوات عند التدقيق أو المساءلة.",
        statement="مطابقة جميع ملفات الموظفين مع كشف الرواتب واستكمال الوثائق الناقصة وتحديث بيانات النظام.",
        success="مطابقة 100% من الملفات ومعالجة جميع الفروقات المكتشفة.",
        evidence="تقرير مطابقة معتمد يبين عدد الملفات والفروقات المعالجة.")
    p3 = sc.rec("2026-01-12 10:45", r0, "high", 78, "صرف بدل العمل الإضافي دون ربطه بسجل الدوام",
        title="ضبط احتساب العمل الإضافي وربطه بسجل الدوام",
        condition="يُصرف بدل العمل الإضافي بناءً على كشوف يعدّها رؤساء الأقسام دون مطابقتها مع سجل الدوام الإلكتروني.",
        criteria="نظام الموظفين الذي يشترط التكليف المسبق وإثبات ساعات العمل الإضافي.",
        effect="مخاطر صرف ساعات غير منفذة فعلياً وزيادة غير مبررة في النفقات.",
        statement="إعداد إجراء مكتوب يشترط التكليف الخطي المسبق ومطابقة الساعات مع سجل الدوام قبل الصرف.",
        success="عدم صرف أي ساعات عمل إضافي غير مثبتة في سجل الدوام.",
        evidence="الإجراء المعتمد ونموذج المطابقة الشهرية.")
    sc.send("2026-01-18 09:00", r0)
    for rec, note in ((p1, "توافق الدائرة وستعتمد نموذجاً موحداً خلال الربع الثاني."),
                      (p2, "توافق الدائرة، وسيُكلَّف موظف بمطابقة الملفات."),
                      (p3, "توافق الدائرة وستربط الصرف بسجل الدوام الإلكتروني.")):
        sc.respond("2026-01-27 11:00", rec, note)
    for rec in (p1, p2, p3):
        sc.accept("2026-02-02 10:00", rec, "الرد واضح ومقبول.")
    sc.to_council("2026-02-04 09:30", r0)
    sc.ratify("2026-02-17 12:00", r0, "صادق المجلس البلدي على التقرير في جلسته العادية.")

    sc.plan("2026-02-22 10:00", p1, "emp_finance1", "2026-05-31", "تنفيذ النموذج الجديد اعتباراً من كشف نيسان.", [
        ("إعداد نموذج اعتماد كشف الرواتب بثلاث مراحل توقيع", "تصميم النموذج وتحديد المسؤول عن كل توقيع.", "نموذج معتمد من المدير المالي.", "نسخة النموذج المعتمد."),
        ("تطبيق النموذج على كشوف شهرين متتاليين", "اعتماد كشفي نيسان وأيار بالنموذج الجديد مع المطابقة.", "كشفان معتمدان بثلاثة توقيعات.", "صور الكشفين والمطابقة."),
    ])
    sc.plan("2026-02-22 10:30", p2, "emp_finance2", "2026-07-31", "مطابقة تدريجية حسب الأقسام.", [
        ("حصر ملفات الموظفين ومطابقتها مع كشف الرواتب", "مراجعة كل ملف مقابل عناصر الراتب.", "قائمة بالفروقات.", "كشف الحصر."),
        ("استكمال الوثائق الناقصة وتحديث بيانات النظام", "طلب القرارات الناقصة وتحديث النظام.", "ملفات مكتملة وبيانات محدثة.", "تقرير المطابقة النهائي."),
    ])
    sc.plan("2026-02-23 09:30", p3, "emp_finance1", "2026-08-31", "", [
        ("إعداد إجراء مكتوب لضبط العمل الإضافي", "صياغة الإجراء واعتماده.", "إجراء معتمد.", "نسخة الإجراء."),
        ("ربط صرف البدل بسجل الدوام الإلكتروني", "مطابقة الساعات شهرياً قبل الصرف.", "مطابقة شهرية مرفقة بالكشف.", "نموذج المطابقة."),
    ])
    for rec in (p1, p2, p3):
        sc.approve_plan("2026-02-26 11:00", rec, "الخطة واقعية ومحددة زمنياً. معتمدة.")
    sc.progress("2026-03-25 12:00", p1, 0, done=True)
    sc.progress("2026-05-25 10:00", p1, 1, done=True)
    sc.evidence("2026-05-25 10:10", p1, 1, "payroll-approval-form.pdf", "نموذج الاعتماد مع كشفي نيسان وأيار.")
    sc.full_closure(p1, "2026-05-26 09:00", "2026-05-28 10:00", "2026-06-15 11:00", "2026-06-16 09:30", "2026-06-30 12:00")
    sc.progress("2026-05-14 13:00", p2, 0, done=True)
    sc.progress("2026-07-28 10:00", p2, 1, done=True)
    sc.evidence("2026-07-28 10:15", p2, 1, "employee-files-reconciliation.pdf", "تقرير المطابقة النهائي.")
    sc.full_closure(p2, "2026-07-29 09:00", "2026-07-30 11:00", "2026-08-11 10:00", "2026-08-12 09:00", "2026-08-25 12:00")
    sc.progress("2026-06-18 11:00", p3, 0, done=True)
    sc.progress("2026-08-27 10:00", p3, 1, done=True)
    sc.evidence("2026-08-27 10:20", p3, 1, "overtime-control-procedure.pdf", "الإجراء المعتمد.")
    sc.full_closure(p3, "2026-08-27 13:00", "2026-08-31 10:00", "2026-09-14 11:00", "2026-09-15 09:00", "2026-09-29 12:00")

    # 2. Cash and treasury audit (Finance): closure, partial, reopened. ------
    r1 = sc.report("2026-04-06 09:30", FINANCE, "تقرير تدقيق إدارة النقدية والصندوق", deadline="2026-04-30")
    c1 = sc.rec("2026-04-06 10:00", r1, "high", 92, "تركز مهام القبض والتسجيل المحاسبي لدى موظف واحد",
        title="الفصل بين مهام أمين الصندوق وتسجيل القيود المحاسبية",
        condition="يتولى أمين الصندوق القبض والصرف وتسجيل السندات في النظام المحاسبي في آن واحد.",
        criteria="مبدأ الفصل بين المهام المتعارضة في نظام الرقابة الداخلية.",
        effect="إمكانية إخفاء عجز نقدي أو تسجيل قيود غير صحيحة دون اكتشافها.",
        statement="فصل مهمة تسجيل القيود عن أمين الصندوق وسحب صلاحية الإدخال المحاسبي من حسابه في النظام.",
        success="عدم وجود أي قيد مسجل من حساب أمين الصندوق بعد تاريخ التطبيق.",
        evidence="قرار إعادة توزيع المهام ومصفوفة الصلاحيات المحدثة.")
    c2 = sc.rec("2026-04-06 10:20", r1, "high", 85, "عدم وجود جرد دوري مستقل للصندوق",
        title="إجراء جرد مفاجئ للصندوق شهرياً وتوثيق نتائجه",
        condition="لم يُنفذ جرد مفاجئ للصندوق خلال عام 2025، ويقتصر الأمر على مطابقة الرصيد نهاية السنة.",
        criteria="نظام الشؤون المالية للهيئات المحلية بشأن الجرد الدوري والمفاجئ للنقدية.",
        effect="تأخر اكتشاف أي عجز أو تجاوز في رصيد الصندوق.",
        statement="تكليف لجنة من خارج قسم الصندوق بإجراء جرد مفاجئ شهرياً وتوثيقه بمحضر موقّع.",
        success="أربعة محاضر جرد شهرية متتالية موقعة على الأقل.",
        evidence="محاضر الجرد الموقعة.")
    c3 = sc.rec("2026-04-06 10:40", r1, "medium", 70, "تأخر إيداع المتحصلات النقدية",
        title="إيداع المتحصلات النقدية في البنك خلال يوم العمل التالي",
        condition="تُحتفظ المتحصلات النقدية في الصندوق لمدة تصل إلى خمسة أيام قبل إيداعها في البنك.",
        criteria="تعليمات الدائرة المالية بإيداع المتحصلات يومياً أو في يوم العمل التالي كحد أقصى.",
        effect="زيادة مخاطر فقدان النقد أو سوء استخدامه.",
        statement="الالتزام بإيداع المتحصلات خلال يوم العمل التالي ومتابعة ذلك بمطابقة يومية.",
        success="إيداع 100% من المتحصلات خلال يوم عمل واحد لثلاثة أشهر متتالية.",
        evidence="كشوف مطابقة الإيداعات البنكية الشهرية.")
    c4 = sc.rec("2026-04-06 11:00", r1, "low", 35, "عدم وضوح نطاق التغطية التأمينية للنقد",
        title="تحديث وثيقة التأمين على النقد في الصندوق وأثناء النقل",
        condition="لم يتضح للتدقيق وجود تغطية تأمينية للنقد المحفوظ في الصندوق أو أثناء نقله إلى البنك.",
        criteria="سياسة البلدية في التأمين على الأصول والنقدية.",
        effect="تحمّل البلدية كامل الخسارة في حال السرقة أو الفقد.",
        statement="التأكد من شمول النقد بوثيقة تأمين سارية أو استصدار وثيقة خاصة.",
        success="وثيقة تأمين سارية تغطي النقد في الصندوق وأثناء النقل.",
        evidence="نسخة من وثيقة التأمين.")
    c5 = sc.rec("2026-04-06 11:20", r1, "medium", 68, "عدم متابعة تسوية السلف المؤقتة",
        title="تسوية السلف النقدية المؤقتة خلال 30 يوماً من صرفها",
        condition="وُجدت سلف نقدية مؤقتة قائمة منذ أكثر من 90 يوماً دون تسوية.",
        criteria="تعليمات السلف المؤقتة التي تحدد مدة التسوية بثلاثين يوماً.",
        effect="بقاء أموال عامة خارج الرقابة لفترات طويلة.",
        statement="تسوية جميع السلف القائمة واعتماد نموذج متابعة شهري لضمان التسوية خلال 30 يوماً.",
        success="عدم وجود سلفة قائمة أكثر من 30 يوماً.",
        evidence="كشف تسوية السلف ونموذج المتابعة.")
    sc.send("2026-04-12 09:00", r1)
    sc.respond("2026-04-26 10:00", c1, "توافق الدائرة وستعيد توزيع المهام قبل نهاية الربع الثالث.")
    sc.respond("2026-04-26 10:15", c2, "توافق الدائرة وستشكّل لجنة جرد مستقلة.")
    sc.respond("2026-04-26 10:30", c3, "توافق الدائرة مع الحاجة لترتيب نقل النقد مع البنك.")
    sc.respond("2026-04-26 10:45", c4, "النقد في الصندوق وأثناء نقله إلى البنك مشمول بوثيقة التأمين الشاملة للبلدية السارية حتى نهاية 2026، ومرفق صورة عنها.", agree=False)
    sc.respond("2026-04-27 09:30", c5, "توافق الدائرة وستسوي السلف القائمة فوراً.")
    for rec in (c1, c2, c3, c5):
        sc.accept("2026-05-04 10:00", rec, "الرد مقبول.")
    sc.accept("2026-05-04 10:30", c4, "اطلع التدقيق على وثيقة التأمين الشاملة وتبيّن أنها تغطي النقد. يُقبل مبرر الدائرة.")
    sc.to_council("2026-05-06 09:30", r1)
    sc.ratify("2026-05-20 12:00", r1, "صادق المجلس على التقرير، وقبل مبرر الدائرة بشأن التأمين.")

    sc.plan("2026-05-26 10:00", c1, "emp_finance1", "2026-08-31", "", [
        ("إصدار قرار إعادة توزيع المهام", "قرار من المدير المالي بفصل المهام.", "قرار معتمد.", "نسخة القرار."),
        ("سحب صلاحية الإدخال المحاسبي من حساب أمين الصندوق", "بالتنسيق مع وحدة تكنولوجيا المعلومات.", "صلاحيات معدلة في النظام.", "تقرير صلاحيات النظام."),
        ("تحديث مصفوفة الصلاحيات المالية", "تحديث المصفوفة واعتمادها.", "مصفوفة محدثة ومعتمدة.", "المصفوفة المعتمدة."),
    ])
    sc.plan("2026-05-26 10:30", c2, "emp_finance2", "2026-10-31", "", [
        ("تشكيل لجنة جرد من خارج قسم الصندوق", "قرار بتشكيل اللجنة.", "لجنة مشكّلة.", "قرار التشكيل."),
        ("تنفيذ الجرد المفاجئ شهرياً لأربعة أشهر", "جرد في مواعيد غير معلنة.", "أربعة محاضر جرد.", "محاضر الجرد الموقعة."),
    ])
    sc.plan("2026-05-27 09:30", c3, "emp_finance2", "2026-10-15", "", [
        ("إعداد جدول يومي لمطابقة التحصيل مع الإيداع", "جدول يبين تاريخ التحصيل والإيداع.", "جدول مطابقة يومي.", "نموذج الجدول."),
        ("الالتزام بالإيداع خلال يوم العمل التالي", "متابعة يومية من رئيس قسم المحاسبة.", "إيداع منتظم.", "كشوف المطابقة."),
    ])
    sc.plan("2026-05-27 10:00", c5, "emp_finance1", "2026-12-31", "", [
        ("حصر السلف القائمة وتسويتها", "مطالبة أصحاب السلف بالتسوية.", "عدم وجود سلف متأخرة.", "كشف التسوية."),
        ("اعتماد نموذج متابعة شهري للسلف", "نموذج يبين تاريخ الصرف والتسوية.", "متابعة شهرية منتظمة.", "النموذج المعتمد."),
    ])
    for rec in (c1, c2, c3, c5):
        sc.approve_plan("2026-06-01 11:00", rec, "الخطة معتمدة.")
    # c1: closed by the council
    sc.progress("2026-07-15 10:00", c1, 0, done=True)
    sc.evidence("2026-07-15 10:10", c1, 0, "cashier-duties-segregation-decision.pdf", "قرار المدير المالي.")
    sc.progress("2026-08-03 12:00", c1, 1, done=True)
    sc.progress("2026-08-12 10:00", c1, 2, done=True)
    sc.evidence("2026-08-12 10:10", c1, 2, "financial-authority-matrix.pdf", "المصفوفة بعد الاعتماد.")
    sc.implemented("2026-08-20 09:00", c1)
    sc.head_review("2026-08-23 10:00", c1, "تم فصل المهام فعلياً والأدلة مكتملة.")
    sc.verify("2026-09-08 11:00", c1, "sufficient", "تحقق التدقيق من سحب الصلاحية في النظام. الأدلة كافية.")
    sc.closure("2026-09-10 09:00", c1, "ملف الإغلاق مكتمل.")
    # c5: sent for closure at the same time, reopened by the council
    sc.progress("2026-08-01 10:00", c5, 0, done=True)
    sc.progress("2026-09-10 11:00", c5, 1, done=True)
    sc.evidence("2026-09-10 11:10", c5, 1, "temporary-advances-settlement.pdf", "كشف التسوية ونموذج المتابعة.")
    sc.implemented("2026-09-15 09:00", c5)
    sc.head_review("2026-09-17 10:00", c5, "السلف القائمة سُوّيت والنموذج معتمد.")
    sc.verify("2026-10-06 11:00", c5, "sufficient", "الأدلة تثبت تسوية السلف القائمة.")
    sc.closure("2026-10-07 09:00", c5, "يُرفع للمجلس للإغلاق.")
    sc.council_decision("2026-10-28 12:00", c1, "يوافق المجلس على إغلاق التوصية.")
    sc.council_decision("2026-10-28 12:15", c5,
        "تبيّن للمجلس من تقرير الربع الثالث وجود سلفتين لم تُسوَّيا خلال المدة المحددة. يُطلب تقديم تقرير شهري بالسلف القائمة "
        "يُرفع للمدير المالي، وإثبات انتظام التسوية لثلاثة أشهر.", accept=False)
    # c2: verified, waiting for the council
    sc.progress("2026-06-20 10:00", c2, 0, done=True)
    sc.progress("2026-08-25 10:00", c2, 1, percent=50)
    sc.progress("2026-10-26 10:00", c2, 1, done=True)
    sc.evidence("2026-10-26 10:10", c2, 1, "surprise-cash-count-minutes.pdf", "محاضر الجرد للأشهر الأربعة.")
    sc.implemented("2026-10-27 09:00", c2)
    sc.head_review("2026-11-02 10:00", c2, "المحاضر مكتملة وموقعة.")
    sc.verify("2026-12-07 11:00", c2, "sufficient", "المحاضر تغطي أربعة أشهر متتالية دون ملاحظات جوهرية.")
    sc.closure("2026-12-08 09:30", c2, "يُرفع للمجلس في جلسته القادمة.")
    # c3: verified as partial, back with the department
    sc.progress("2026-07-05 10:00", c3, 0, done=True)
    sc.progress("2026-10-11 10:00", c3, 1, done=True)
    sc.evidence("2026-10-11 10:10", c3, 1, "bank-deposit-reconciliation-oct.pdf", "كشف مطابقة تشرين الأول.")
    sc.implemented("2026-10-12 09:00", c3)
    sc.head_review("2026-10-14 10:00", c3, "تم الالتزام بالإيداع اليومي.")
    sc.verify("2026-11-24 11:00", c3, "partial", "التنفيذ بدأ لكن الأدلة لا تغطي فترة كافية.",
        rejected_items="كشف مطابقة الإيداعات المقدَّم.",
        rejection_reason="الكشف يغطي أسبوعين فقط من تشرين الأول، ولا يثبت انتظام الإيداع خلال فترة كافية.",
        required_action="تقديم كشوف مطابقة الإيداعات لثلاثة أشهر متتالية (تشرين الأول – كانون الأول 2026) معتمدة من رئيس قسم المحاسبة.",
        action_deadline="2027-01-10")

    # 3. Building permits audit (Engineering): execution to verification. ---
    r2 = sc.report("2026-06-08 10:00", ENGINEERING, "تقرير تدقيق إجراءات ترخيص الأبنية", deadline="2026-07-02")
    b1 = sc.rec("2026-06-08 10:30", r2, "high", 88, "الاعتماد على معاملات ورقية متعددة المراحل",
        title="أتمتة دورة معاملة رخصة البناء وربطها بالأرشيف الإلكتروني",
        condition="تمر معاملة رخصة البناء بتسع مراحل ورقية، ومتوسط مدة إنجازها 47 يوماً.",
        criteria="خطة التحول الرقمي للبلدية ومعيار إنجاز الرخصة خلال 30 يوماً.",
        effect="تأخير معاملات المواطنين وصعوبة تتبع المعاملة ومساءلة المسؤول عن التأخير.",
        statement="أتمتة دورة المعاملة إلكترونياً وربط كل مرحلة بالأرشيف الإلكتروني للمخططات.",
        success="إنجاز 80% من الرخص خلال 30 يوماً بعد التشغيل.",
        evidence="وثيقة المتطلبات، محضر التشغيل، وتقرير مدد الإنجاز.")
    b2 = sc.rec("2026-06-08 10:50", r2, "high", 90, "غياب توثيق الكشف الميداني",
        title="إلزام المهندس المختص بزيارة ميدانية موثقة قبل إصدار الرخصة",
        condition="لم يُعثر في 11 من أصل 30 ملفاً على ما يثبت الكشف الميداني قبل إصدار الرخصة.",
        criteria="نظام الأبنية والتنظيم للهيئات المحلية الذي يشترط الكشف على الموقع.",
        effect="إصدار رخص لا تطابق واقع الموقع، وما يتبعه من مخالفات ونزاعات.",
        statement="اعتماد نموذج زيارة ميدانية موحد يوقعه المهندس ويُرفق بملف الرخصة قبل إصدارها.",
        success="وجود نموذج زيارة موقّع في 100% من ملفات الرخص الجديدة.",
        evidence="النموذج المعتمد وعينة من الملفات.")
    b3 = sc.rec("2026-06-08 11:10", r2, "medium", 60, "تعدد جداول الرسوم المستخدمة",
        title="توحيد جدول رسوم الترخيص ونشره للجمهور",
        condition="تُستخدم ثلاثة جداول رسوم مختلفة في قسم الترخيص، ولا يوجد جدول منشور للمواطنين.",
        criteria="مبدأ الشفافية وتعليمات وزارة الحكم المحلي بشأن نشر الرسوم.",
        effect="تفاوت الرسوم المحصلة لمعاملات متماثلة وتراجع ثقة المواطنين.",
        statement="اعتماد جدول رسوم موحد من المجلس ونشره على موقع البلدية وفي قاعة خدمة الجمهور.",
        success="جدول واحد معتمد ومنشور، واستخدامه في جميع المعاملات.",
        evidence="الجدول المعتمد وما يثبت نشره.")
    b4 = sc.rec("2026-06-08 11:30", r2, "medium", 55, "عدم وجود متابعة لاحقة لمطابقة البناء للمخططات",
        title="مراجعة عينة من رخص 2025 للتحقق من مطابقة البناء للمخططات",
        condition="لا تُجرى متابعة لاحقة للتحقق من التزام المرخَّص لهم بالمخططات المعتمدة.",
        criteria="نظام الأبنية والتنظيم بشأن الرقابة على البناء.",
        effect="انتشار مخالفات البناء دون اكتشافها.",
        statement="مراجعة عينة عشوائية من رخص 2025 ميدانياً وإحالة المخالفات لقسم الرقابة على البناء.",
        success="مراجعة 40 رخصة على الأقل وإحالة جميع المخالفات.",
        evidence="تقرير مراجعة العينة وقائمة الفحص.")
    b5 = sc.rec("2026-06-08 11:50", r2, "medium", 58, "حفظ المخططات ورقياً فقط",
        title="أرشفة المخططات الهندسية المعتمدة إلكترونياً مع فهرسة قابلة للبحث",
        condition="تُحفظ المخططات المعتمدة ورقياً فقط، ويتعذر الوصول السريع إليها عند الحاجة.",
        criteria="سياسة الأرشفة الإلكترونية في البلدية.",
        effect="مخاطر تلف أو فقدان المخططات وبطء خدمة المواطنين.",
        statement="مسح المخططات المعتمدة للسنوات 2023–2025 ضوئياً وفهرستها حسب رقم القطعة والحوض.",
        success="أرشفة وفهرسة 100% من مخططات السنوات الثلاث.",
        evidence="تقرير من نظام الأرشفة بعدد الملفات المفهرسة لكل سنة.")
    sc.send("2026-06-14 09:00", r2)
    for index, rec in enumerate((b1, b2, b3, b4, b5)):
        sc.respond(f"2026-06-29 10:{index * 10:02d}", rec, "توافق دائرة الهندسة على التوصية وستقدم خطة العمل بعد المصادقة.")
    for rec in (b1, b2, b3, b4, b5):
        sc.accept("2026-07-06 10:00", rec, "الرد مقبول.")
    sc.to_council("2026-07-08 09:30", r2)
    sc.ratify("2026-07-22 12:00", r2, "صادق المجلس على التقرير وأكد على أولوية أتمتة الترخيص.")

    sc.plan("2026-07-29 10:00", b1, "emp_eng1", "2027-02-28", "بالتنسيق مع وحدة تكنولوجيا المعلومات.", [
        ("إعداد وثيقة متطلبات النظام الإلكتروني", "حصر مراحل المعاملة والنماذج.", "وثيقة متطلبات.", "الوثيقة المعتمدة."),
        ("اعتماد المتطلبات مع وحدة تكنولوجيا المعلومات", "مراجعة المتطلبات واعتمادها.", "متطلبات معتمدة.", "محضر الاعتماد."),
        ("تطوير النظام وربطه بالأرشيف الإلكتروني", "تطوير واختبار النظام.", "نظام جاهز للتشغيل.", "محضر الاختبار."),
    ])
    sc.revise_plan("2026-08-03 10:00", b1,
        "الخطة لا تتضمن مرحلة لتدريب موظفي قسم الترخيص قبل التشغيل، ولا تحدد مؤشراً لقياس مدة إنجاز المعاملة. يرجى استكمالها.")
    sc.plan("2026-08-06 11:00", b1, "emp_eng1", "2027-02-28", "أضيفت مرحلة التدريب ومؤشر مدة الإنجاز.", [
        ("إعداد وثيقة متطلبات النظام الإلكتروني", "حصر مراحل المعاملة والنماذج.", "وثيقة متطلبات.", "الوثيقة المعتمدة."),
        ("اعتماد المتطلبات مع وحدة تكنولوجيا المعلومات", "مراجعة المتطلبات واعتمادها.", "متطلبات معتمدة.", "محضر الاعتماد."),
        ("تطوير النظام وربطه بالأرشيف الإلكتروني", "تطوير واختبار النظام.", "نظام جاهز للتشغيل.", "محضر الاختبار."),
        ("تدريب الموظفين وتشغيل النظام وقياس مدة الإنجاز", "تدريب موظفي الترخيص والتشغيل الفعلي.", "نظام عامل ومؤشر شهري لمدة الإنجاز.", "سجل التدريب وتقرير المدد."),
    ])
    sc.approve_plan("2026-08-10 10:00", b1, "الخطة المعدلة مكتملة. معتمدة.")
    sc.plan("2026-07-29 10:30", b2, "emp_eng1", "2026-11-30", "", [
        ("اعتماد نموذج الزيارة الميدانية", "تصميم النموذج واعتماده.", "نموذج معتمد.", "النموذج."),
        ("تطبيق النموذج على جميع طلبات الترخيص الجديدة", "إرفاق النموذج بكل ملف.", "ملفات مكتملة.", "عينة من الملفات."),
        ("مراجعة عينة من الملفات للتحقق من الالتزام", "مراجعة 20 ملفاً.", "تقرير التزام.", "تقرير المراجعة."),
    ])
    sc.plan("2026-07-30 09:30", b3, "emp_eng1", "2026-12-31", "", [
        ("إعداد جدول الرسوم الموحد", "دمج الجداول الثلاثة.", "مسودة جدول موحد.", "المسودة."),
        ("اعتماد الجدول ونشره على موقع البلدية", "عرضه على المجلس ونشره.", "جدول معتمد ومنشور.", "الجدول المنشور."),
    ])
    sc.plan("2026-07-30 10:00", b4, "emp_eng1", "2026-12-15", "", [
        ("سحب عينة عشوائية من رخص 2025", "اختيار 40 رخصة عشوائياً.", "قائمة العينة.", "قائمة العينة."),
        ("فحص مطابقة العينة ميدانياً", "زيارة المواقع وتعبئة قائمة الفحص.", "قوائم فحص مكتملة.", "قائمة الفحص."),
        ("إحالة المخالفات لقسم الرقابة على البناء", "إحالة رسمية لكل مخالفة.", "إحالات موثقة.", "تقرير المراجعة."),
    ])
    sc.plan("2026-07-30 10:30", b5, "emp_eng1", "2026-11-15", "", [
        ("مسح المخططات ضوئياً ورفعها إلى نظام الأرشفة", "مسح مخططات 2023–2025.", "ملفات مؤرشفة.", "قائمة الملفات."),
        ("فهرسة الملفات حسب رقم القطعة والحوض", "إدخال بيانات الفهرسة.", "أرشيف قابل للبحث.", "تقرير من نظام الأرشفة."),
    ])
    for rec in (b2, b3, b4, b5):
        sc.approve_plan("2026-08-04 11:00", rec, "الخطة معتمدة.")
    # b1: on track
    sc.progress("2026-09-30 10:00", b1, 0, done=True)
    sc.progress("2026-11-12 10:00", b1, 1, done=True)
    sc.evidence("2026-11-12 10:10", b1, 1, "permits-system-requirements.pdf", "وثيقة المتطلبات المعتمدة.")
    sc.progress("2026-12-08 12:00", b1, 2, percent=40)
    # b2: deadline passed with work still open (overdue)
    sc.progress("2026-09-08 10:00", b2, 0, done=True)
    sc.evidence("2026-09-08 10:10", b2, 0, "site-visit-form.pdf", "النموذج المعتمد.")
    sc.progress("2026-10-20 11:00", b2, 1, percent=60)
    # b3: waiting for the head's review
    sc.progress("2026-10-15 10:00", b3, 0, done=True)
    sc.progress("2026-12-03 10:00", b3, 1, done=True)
    sc.evidence("2026-12-03 10:10", b3, 1, "licensing-fees-schedule.pdf", "الجدول المعتمد والمنشور.")
    sc.implemented("2026-12-10 09:30", b3)
    # b4: submitted to audit for verification
    sc.progress("2026-09-15 10:00", b4, 0, done=True)
    sc.progress("2026-11-20 10:00", b4, 1, done=True)
    sc.evidence("2026-11-20 10:10", b4, 1, "plans-conformity-checklist.pdf", "قائمة الفحص المستخدمة.")
    sc.progress("2026-12-05 10:00", b4, 2, done=True)
    sc.evidence("2026-12-05 10:10", b4, 2, "permits-sample-review-2025.pdf", "تقرير مراجعة العينة.")
    sc.implemented("2026-12-07 09:00", b4)
    sc.head_review("2026-12-09 10:00", b4, "المراجعة مكتملة والمخالفات أُحيلت.")
    # b5: evidence found insufficient
    sc.progress("2026-10-20 10:00", b5, 0, done=True)
    sc.progress("2026-11-10 10:00", b5, 1, done=True)
    sc.evidence("2026-11-10 10:10", b5, 1, "archived-drawings-list.pdf", "قائمة الملفات المؤرشفة.")
    sc.implemented("2026-11-11 09:00", b5)
    sc.head_review("2026-11-13 10:00", b5, "الأرشفة منجزة.")
    sc.verify("2026-12-02 11:00", b5, "insufficient", "الأدلة لا تثبت اكتمال التنفيذ.",
        rejected_items="قائمة المخططات المؤرشفة.",
        rejection_reason="القائمة لا تثبت إتمام الفهرسة ولا تشمل مخططات عام 2023.",
        required_action="تقديم تقرير من نظام الأرشفة يبين عدد الملفات المفهرسة لكل سنة (2023–2025) مع عينة بحث بأرقام القطع.",
        action_deadline="2027-01-05")

    # 4. Procurement audit 2025 (Finance): plans in review. -----------------
    r3 = sc.report("2026-08-17 09:30", FINANCE, "تقرير تدقيق المشتريات والعطاءات لعام 2025", deadline="2026-09-10")
    q1 = sc.rec("2026-08-17 10:00", r3, "medium", 65, "غياب تقييم موثق لأداء الموردين",
        title="اعتماد سجل مركزي للموردين مع تقييم سنوي لأدائهم",
        condition="لا يوجد سجل موحد للموردين، ولا يُقيَّم أداؤهم قبل دعوتهم لعطاءات جديدة.",
        criteria="نظام المشتريات العامة بشأن تأهيل الموردين وتقييمهم.",
        effect="التعاقد المتكرر مع موردين ذوي أداء ضعيف.",
        statement="إنشاء سجل مركزي للموردين في النظام المالي وتقييم أدائهم سنوياً وفق معايير معتمدة.",
        success="سجل محدث وتقييم سنوي لجميع الموردين النشطين.",
        evidence="معايير التقييم ونتائج أول تقييم.")
    q2 = sc.rec("2026-08-17 10:20", r3, "high", 90, "تجزئة أوامر الشراء",
        title="منع تجزئة المشتريات للالتفاف على سقوف الصلاحيات المالية",
        condition="رُصدت 14 حالة شراء من المورد نفسه خلال أسبوعين بمبالغ تقل كل منها عن سقف استدراج العروض.",
        criteria="نظام المشتريات العامة الذي يحظر تجزئة المشتريات.",
        effect="الالتفاف على المنافسة وضياع فرص أسعار أفضل.",
        statement="حظر تجزئة المشتريات بتعميم رسمي وتفعيل رقابة دورية على أوامر الشراء المتكررة.",
        success="عدم رصد حالات تجزئة في المراجعات الربعية.",
        evidence="التعميم ونتائج المراجعة الربعية.")
    q3 = sc.rec("2026-08-17 10:40", r3, "high", 80, "تداخل عضوية لجنتي الشراء والاستلام",
        title="الفصل بين عضوية لجنة الشراء ولجنة الاستلام",
        condition="يشارك عضوان من لجنة الشراء في لجنة الاستلام للمواد نفسها.",
        criteria="مبدأ الفصل بين المهام في نظام المشتريات العامة.",
        effect="ضعف الرقابة على مطابقة المواد الموردة للمواصفات.",
        statement="تشكيل لجنة استلام دائمة من غير أعضاء لجنة الشراء مع تدوير عضويتها.",
        success="عدم وجود تداخل في عضوية اللجنتين.",
        evidence="قرار تشكيل لجنة الاستلام.")
    q4 = sc.rec("2026-08-17 11:00", r3, "low", 40, "عدم اكتمال ملفات العطاءات",
        title="حفظ عروض الأسعار ومحاضر الفتح في ملف العطاء الإلكتروني",
        condition="لا تُحفظ جميع عروض الأسعار ومحاضر فتح العروض في ملف العطاء.",
        criteria="نظام المشتريات العامة بشأن توثيق إجراءات الشراء.",
        effect="صعوبة التحقق اللاحق من سلامة الإحالة.",
        statement="حفظ جميع وثائق العطاء في ملف إلكتروني موحد لكل عطاء.",
        success="اكتمال وثائق جميع العطاءات الجديدة.",
        evidence="عينة من ملفات العطاءات الإلكترونية.")
    sc.send("2026-08-23 09:00", r3)
    for index, rec in enumerate((q1, q2, q3, q4)):
        sc.respond(f"2026-09-08 11:{index * 10:02d}", rec, "توافق الدائرة المالية على التوصية.")
    for rec in (q1, q2, q3, q4):
        sc.accept("2026-09-15 10:00", rec, "الرد مقبول.")
    sc.to_council("2026-09-22 09:30", r3)
    sc.ratify("2026-10-14 12:00", r3, "صادق المجلس على التقرير.")
    # q3: done quickly, verified, awaiting referral to the council
    sc.plan("2026-10-20 10:00", q3, "emp_finance1", "2026-11-30", "", [
        ("إصدار قرار تشكيل لجنة الاستلام", "قرار يحدد الأعضاء ومدة العضوية.", "قرار معتمد.", "نسخة القرار."),
        ("تطبيق القرار على المشتريات الجديدة", "استلام المواد من خلال اللجنة الجديدة.", "محاضر استلام موقعة من اللجنة.", "عينة محاضر."),
    ])
    sc.approve_plan("2026-10-23 10:00", q3, "الخطة معتمدة.")
    sc.progress("2026-11-09 10:00", q3, 0, done=True)
    sc.evidence("2026-11-09 10:10", q3, 0, "receiving-committee-decision.pdf", "قرار التشكيل.")
    sc.progress("2026-11-25 10:00", q3, 1, done=True)
    sc.implemented("2026-11-26 09:00", q3)
    sc.head_review("2026-11-30 10:00", q3, "اللجنة الجديدة تعمل منذ منتصف تشرين الثاني.")
    sc.verify("2026-12-14 11:00", q3, "sufficient", "قرار التشكيل يحقق الفصل المطلوب.")
    # q2: plan returned for revision
    sc.plan("2026-11-20 10:00", q2, "emp_finance1", "2027-02-28", "", [
        ("إصدار تعميم بحظر تجزئة المشتريات", "تعميم من رئيس البلدية.", "تعميم صادر.", "نسخة التعميم."),
        ("مراجعة أوامر الشراء ربعياً", "مراجعة أوامر الشراء لكل ربع.", "تقرير ربعي.", "التقرير الربعي."),
    ])
    sc.revise_plan("2026-12-03 10:00", q2,
        "الخطة لا تحدد آلية للرقابة على أوامر الشراء المتكررة لنفس المورد خلال فترة قصيرة. "
        "يرجى إضافة خطوة لتفعيل تنبيه في النظام المالي وتحديد المسؤول عن المراجعة.")
    # q1: plan submitted, waiting for audit review; q4: plan not yet submitted
    sc.plan("2026-12-08 10:00", q1, "emp_finance2", "2027-03-31", "", [
        ("إعداد معايير تقييم الموردين", "معايير الجودة والالتزام بالمواعيد والسعر.", "معايير معتمدة.", "المعايير."),
        ("إنشاء السجل المركزي للموردين في النظام المالي", "إدخال بيانات الموردين النشطين.", "سجل مكتمل.", "تقرير من النظام."),
        ("تنفيذ أول تقييم سنوي للموردين", "تقييم جميع الموردين النشطين.", "نتائج التقييم.", "تقرير التقييم."),
    ])

    # 5. Road maintenance contracts (Engineering): with the council. --------
    r4 = sc.report("2026-10-05 09:30", ENGINEERING, "تقرير تدقيق عقود صيانة الطرق والبنية التحتية", deadline="2026-10-29")
    w1 = sc.rec("2026-10-05 10:00", r4, "high", 87, "صرف دفعات دون استلام فني",
        title="ربط صرف الدفعات المرحلية بمحاضر استلام فني موقّعة",
        condition="صُرفت ثلاث دفعات مرحلية لعقود صيانة الطرق قبل توقيع محاضر الاستلام الفني للأعمال.",
        criteria="شروط العقود ونظام الشؤون المالية بشأن الصرف مقابل الإنجاز.",
        effect="صرف مبالغ مقابل أعمال غير منجزة أو غير مطابقة.",
        statement="عدم صرف أي دفعة إلا بعد إرفاق محضر استلام فني موقّع من مهندس الإشراف.",
        success="إرفاق محضر استلام بكل دفعة مصروفة.",
        evidence="عينة من الدفعات مع محاضر الاستلام.")
    w2 = sc.rec("2026-10-05 10:20", r4, "medium", 62, "الصيانة علاجية لا وقائية",
        title="اعتماد خطة صيانة وقائية سنوية للطرق مبنية على مسح ميداني",
        condition="تقتصر أعمال الصيانة على معالجة الشكاوى، ولا توجد خطة صيانة وقائية.",
        criteria="أفضل الممارسات في إدارة الأصول البلدية.",
        effect="ارتفاع كلفة الصيانة وتدهور الطرق بسرعة أكبر.",
        statement="إجراء مسح ميداني لحالة الطرق واعتماد خطة صيانة وقائية سنوية مرتبة حسب الأولوية.",
        success="خطة سنوية معتمدة وتنفيذ 80% منها.",
        evidence="تقرير المسح والخطة المعتمدة.")
    w3 = sc.rec("2026-10-05 10:40", r4, "high", 78, "عدم تطبيق غرامات التأخير",
        title="تطبيق غرامات التأخير المنصوص عليها في عقود الصيانة",
        condition="تأخر تنفيذ عقدين لأكثر من 60 يوماً دون احتساب غرامات التأخير المنصوص عليها.",
        criteria="شروط العقود الموقعة ونظام المشتريات العامة.",
        effect="ضياع حقوق مالية للبلدية وضعف التزام المقاولين.",
        statement="احتساب غرامات التأخير على العقود المتأخرة وتطبيقها على العقود الجديدة.",
        success="احتساب الغرامات على جميع العقود المتأخرة.",
        evidence="كشف احتساب الغرامات.")
    sc.send("2026-10-12 09:00", r4)
    sc.respond("2026-10-27 10:00", w1, "توافق الدائرة وستُلزم مهندسي الإشراف بمحاضر الاستلام.")
    sc.respond("2026-10-27 10:20", w2, "توافق الدائرة وستبدأ المسح الميداني في الربع الأول.")
    sc.respond("2026-10-28 09:30", w3, "توافق الدائرة على التوصية.")
    sc.accept("2026-11-03 10:00", w1, "الرد مقبول.")
    sc.accept("2026-11-03 10:10", w2, "الرد مقبول.")
    sc.return_response("2026-11-03 10:20", w3,
        "الرد لا يوضح كيف ستُحتسب غرامات التأخير على العقدين المتأخرين ولا الجهة المسؤولة عن احتسابها. يرجى استكمال الرد.")
    sc.respond("2026-11-09 11:00", w3,
        "توافق الدائرة. سيحتسب قسم العقود الغرامات على العقدين المتأخرين بالتنسيق مع الدائرة القانونية، وتُخصم من الدفعة الختامية.")
    sc.accept("2026-11-12 10:00", w3, "الرد المعدل مقبول.")
    sc.to_council("2026-11-18 09:30", r4)

    # 6. Property tax collection review (Finance, advisory): responses. -----
    r5 = sc.report("2026-11-16 09:30", FINANCE, "مراجعة استشارية لإجراءات تحصيل ضريبة الأبنية والأراضي",
                   engagement="advisory", deadline="2026-12-21")
    t1 = sc.rec("2026-11-16 10:00", r5, "high", 75, "عدم تحديث قوائم المكلفين",
        title="مطابقة قوائم المكلفين مع سجلات الأراضي والتنظيم سنوياً",
        condition="لا تُطابق قوائم المكلفين بضريبة الأبنية مع رخص البناء الجديدة، فتبقى أبنية غير مدرجة.",
        criteria="قانون ضريبة الأبنية والأراضي بشأن حصر العقارات الخاضعة للضريبة.",
        effect="فوات إيرادات مستحقة على البلدية.",
        statement="مطابقة قوائم المكلفين سنوياً مع رخص البناء الصادرة وسجلات دائرة الأراضي.",
        success="إدراج جميع الأبنية المرخصة حديثاً في قوائم المكلفين.",
        evidence="تقرير المطابقة السنوي.")
    t2 = sc.rec("2026-11-16 10:20", r5, "medium", 50, "ضعف متابعة المتأخرين عن السداد",
        title="إرسال إشعارات تذكير آلية للمكلفين المتأخرين عن السداد",
        condition="لا تُرسل إشعارات منتظمة للمكلفين المتأخرين، وتتراكم الذمم لسنوات.",
        criteria="أفضل الممارسات في إدارة الإيرادات المحلية.",
        effect="تراكم الذمم وتراجع نسبة التحصيل.",
        statement="تفعيل إشعارات تذكير آلية عبر الرسائل النصية للمكلفين المتأخرين.",
        success="رفع نسبة التحصيل السنوية بما لا يقل عن 10%.",
        evidence="تقرير الإشعارات المرسلة ونسب التحصيل.")
    t3 = sc.rec("2026-11-16 10:40", r5, "high", 70, "صلاحيات تعديل واسعة على أرصدة المكلفين",
        title="حصر صلاحية تعديل أرصدة المكلفين بموظف مخوّل وبموافقة مسبقة",
        condition="يملك ستة موظفين صلاحية تعديل أرصدة المكلفين في النظام دون موافقة مسبقة.",
        criteria="مبدأ الحد الأدنى من الصلاحيات والفصل بين المهام.",
        effect="إمكانية تخفيض ذمم مستحقة دون مبرر.",
        statement="حصر صلاحية التعديل بموظف واحد مخوّل، واشتراط موافقة مسبقة موثقة لكل تعديل.",
        success="عدم وجود تعديل على الأرصدة دون موافقة مسبقة.",
        evidence="تقرير صلاحيات النظام ونماذج الموافقة.")
    sc.send("2026-11-23 09:00", r5)
    sc.respond("2026-12-04 10:00", t3,
        "لا ترى الدائرة حاجة للتعديل، إذ يسجل النظام كل تعديل على الأرصدة باسم المستخدم وتاريخه.", agree=False)
    sc.respond("2026-12-09 11:00", t2, "توافق الدائرة وستفعّل خدمة الرسائل النصية بالتعاون مع وحدة تكنولوجيا المعلومات.")
    sc.return_response("2026-12-10 10:00", t3,
        "سجل التعديلات يكشف التعديل بعد حدوثه ولا يمنع التعديل غير المصرح به. يرجى إعادة النظر في الرد أو اقتراح ضوابط بديلة موثقة.")

    # 7. Machinery audit (Engineering): still a draft. ----------------------
    r6 = sc.report("2026-12-10 09:30", ENGINEERING, "تقرير تدقيق إدارة الآليات والمعدات الهندسية", deadline="2027-01-10")
    sc.rec("2026-12-10 10:00", r6, "medium", 58, "غياب سجلات تشغيل الآليات",
        title="إعداد سجل تشغيل لكل آلية يتضمن ساعات العمل واستهلاك الوقود",
        condition="لا توجد سجلات تشغيل للآليات الثقيلة تبين ساعات العمل وأماكنها.",
        criteria="تعليمات إدارة الأصول والمركبات الحكومية.",
        effect="صعوبة الرقابة على استخدام الآليات وتكاليف تشغيلها.",
        statement="إعداد سجل تشغيل يومي لكل آلية يوقعه السائق والمشرف.",
        success="سجلات تشغيل مكتملة لجميع الآليات.",
        evidence="عينة من سجلات التشغيل.")
    sc.rec("2026-12-11 10:00", r6, "high", 82, "صرف الوقود دون ربطه بالتشغيل",
        title="ربط صرف الوقود بأوامر تشغيل معتمدة ومطابقة شهرية للاستهلاك",
        condition="يُصرف الوقود للآليات بكميات ثابتة شهرياً دون ربطها بساعات التشغيل الفعلية.",
        criteria="نظام الشؤون المالية بشأن ضبط صرف المحروقات.",
        effect="مخاطر هدر الوقود أو استخدامه لغير أغراض العمل.",
        statement="عدم صرف الوقود إلا بأمر تشغيل معتمد، ومطابقة الاستهلاك شهرياً مع ساعات التشغيل.",
        success="مطابقة شهرية للاستهلاك وانخفاض الفروقات غير المبررة.",
        evidence="أوامر التشغيل وتقارير المطابقة الشهرية.")


class Command(BaseCommand):
    help = "Reset a municipality's operational data and seed the presentation set (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--municipality", default=MUNICIPALITY)
        parser.add_argument("--apply", action="store_true", help="Perform the reset and seed.")
        parser.add_argument(
            "--evidence-keys",
            help="JSON manifest of pre-uploaded evidence (file name -> stored_name, username).",
        )

    def handle(self, *args, **options):
        municipality, departments, users = load_context(options["municipality"])
        blockers = genuine_data_blockers(municipality)
        if blockers:
            raise CommandError("Refusing to reset: " + "; ".join(blockers) + ".")
        evidence_keys = None
        if options["evidence_keys"]:
            evidence_keys = json.loads(Path(options["evidence_keys"]).read_text(encoding="utf-8"))
            missing = [name for name in DOCUMENTS if name not in evidence_keys]
            if missing:
                raise CommandError(f"--evidence-keys lacks: {', '.join(missing)}")
        else:
            missing = [name for name in DOCUMENTS if not (ASSETS / name).exists()]
            if missing:
                raise CommandError(f"Evidence files missing in {ASSETS}: {', '.join(missing)}")

        self.stdout.write(f"Database: {connection_label()}")
        self.stdout.write("Would remove:" if not options["apply"] else "Removing:")
        for label, qs in reset_querysets(municipality).items():
            self.stdout.write(f"  {qs.count():>6}  {label}")
        self.stdout.write("  +  database cache (core_cache)")
        self.stdout.write("Keeps:")
        for label, count in preserved_counts(municipality).items():
            self.stdout.write(f"  {count:>6}  {label}")
        if not options["apply"]:
            self.stdout.write(self.style.WARNING("Dry run: nothing changed. Re-run with --apply."))
            return

        real_now = timezone.now
        clock = Clock(real_now)
        with transaction.atomic():
            reset(municipality)
            with mock.patch.object(timezone, "now", clock.now):
                seed(Scenario(municipality, departments, users, clock, evidence_keys))
            from apps.followup.services import generate_followup_report
            from apps.notifications.services import run_reminders

            reminders = run_reminders()
            Notification.objects.filter(
                user__municipality=municipality,
                sent_at__lt=timezone.now() - timedelta(days=READ_AFTER_DAYS),
            ).update(is_read=True)
            generate_followup_report(municipality, users["audit1"], date(2026, 7, 1), date(2026, 9, 30))
            clear_caches()

        self.stdout.write(self.style.SUCCESS(f"Seeded. Reminder pass sent {reminders} reminder(s)."))
        rows = (
            Recommendation.objects.filter(report__municipality=municipality)
            .values("status", "resolution").annotate(n=Count("id")).order_by("status")
        )
        for row in rows:
            suffix = f" ({row['resolution']})" if row["resolution"] else ""
            self.stdout.write(f"  {row['n']:>3}  {row['status']}{suffix}")


def connection_label():
    db = settings.DATABASES["default"]
    return f"{db.get('HOST') or 'local'}/{db.get('NAME')}"
