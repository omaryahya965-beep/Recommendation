"""A test world equivalent to the live data behind QA round 3's wrong answers.

Built through the workflow services (real audit trails), never with
production ids. Finance holds the cases the questions are about; Engineering
holds two cases a Finance head or employee must never be told about.

    overdue      partial; plan date 76 days ago, the audit-set deadline 80
                 days ago (binding): 80 days overdue (the model said 76)
    reopened     reopened by the council with a stored reason (REC-0052)
    reopened_closed  reopened, resubmitted and closed again (REC-0049)
    closed       closed by the council (REC-0047)
    closure      awaiting the council's closure decision (REC-0053)
    insufficient returned for insufficient evidence (REC-0054)
    audit_wait   submitted for verification: Internal Audit acts
    in_progress  approved plan, being implemented
    response     awaiting the department's response, with a deadline
    eng_ratify   Engineering, awaiting the council's ratification of its
                 report (REC-0033 — not a closure decision)
    eng_response Engineering, awaiting response (REC-0048)
    draft        the audit draft from make_world (one draft recommendation)
"""
import inspect
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.audits.models import AuditReport, Recommendation
from apps.core.testing import make_world
from apps.workflow import services
from apps.workflow.models import ActionPlan, VerificationDecision

REOPEN_REASON = "Attach the signed minutes of the procurement committee"
REOPEN_REASON_2 = "Add the Q3 bank reconciliation"
CRITERIA = dict.fromkeys(("executed", "approved", "applied", "effect", "sufficient", "sustained"), "yes")


def _verify(rec, user, **kwargs):
    # The same fixture also runs against code from before the criteria rule.
    if "criteria" not in inspect.signature(services.verify).parameters:
        kwargs.pop("criteria", None)
    services.verify(rec, user, **kwargs)


def build():
    muni, finance, users, draft_report, draft = make_world()
    engineering = users["other_head"].department
    audit, head, council = users["audit"], users["head"], users["council"]
    today = timezone.localdate()
    AuditReport.objects.create(
        municipality=muni, department=finance, title="Unsent draft report", engagement_type="assurance",
        created_by=audit,
    )

    def report(title, department, deadline_days=14):
        return AuditReport.objects.create(
            municipality=muni, department=department, title=title, engagement_type="assurance",
            created_by=audit, response_deadline=today + timedelta(days=deadline_days),
        )

    def case(rpt, title, risk="medium"):
        return Recommendation.objects.create(
            report=rpt, text=f"العنوان:\n{title}\nالتوصية:\nFix {title}.", risk_level=risk,
        )

    def through_council(rpt, recs, eng=False):
        services.submit_report_to_department(rpt, audit)
        for rec in recs:
            rec.refresh_from_db()
            services.submit_response(rec, users["other_head"] if eng else head, decision="agree", justification="Agreed")
            rec.refresh_from_db()
            services.review_response(rec, audit, accept=True, notes="Accepted")
        rpt.refresh_from_db()
        services.submit_report_to_council(rpt, audit)

    def plan(rec, employee, steps=2):
        rec.refresh_from_db()
        services.submit_action_plan(rec, head, {
            "responsible_employee": users[employee],
            "target_date": today + timedelta(days=30),
            "notes": "",
            "steps": [{"title": f"Step {i + 1}", "order": i} for i in range(steps)],
        })
        rec.refresh_from_db()
        services.review_action_plan(rec, audit, approve=True, notes="Approved")
        rec.refresh_from_db()

    def to_audit(rec, employee):
        for step in rec.action_plan.steps.order_by("order"):
            services.update_step_progress(rec, step, users[employee], is_done=True)
        services.add_evidence(rec, users[employee], file=SimpleUploadedFile("proof.pdf", b"%PDF-1.4 qa3"), notes="proof")
        rec.refresh_from_db()
        services.mark_implemented(rec, users[employee])
        rec.refresh_from_db()
        services.review_implementation(rec, head, accept=True, notes="Complete")
        rec.refresh_from_db()

    def refer(rec):
        _verify(rec, audit, decision="sufficient", criteria=CRITERIA)
        rec.refresh_from_db()
        services.submit_for_closure(rec, audit, notes="Ready")
        rec.refresh_from_db()

    def council_decides(rec, accept, notes=""):
        services.council_closure(rec, council, accept=accept, notes=notes)
        rec.refresh_from_db()

    # Finance, ratified report with the execution-stage cases.
    main = report("Procurement and cash audit", finance)
    names = ("overdue", "reopened", "reopened_closed", "closed", "closure", "insufficient", "audit_wait", "in_progress")
    cases = {name: case(main, f"Finance case {name.replace('_', ' ')}") for name in names}
    through_council(main, cases.values())
    main.refresh_from_db()
    services.ratify_report(main, council, notes="Ratified")
    employees = {"reopened": "emp2", "insufficient": "emp2"}
    for name, rec in cases.items():
        plan(rec, employees.get(name, "emp"))

    rec = cases["overdue"]
    to_audit(rec, "emp")
    _verify(rec, audit, decision="partial", rejected_items="Q2 bank statements",
                    rejection_reason="Unsigned", required_action="Sign them", action_deadline=today + timedelta(days=5),
                    criteria=dict(CRITERIA, effect="no"))
    # An old case: its dates are in the past (no service accepts a past date).
    ActionPlan.objects.filter(recommendation=rec).update(target_date=today - timedelta(days=76))
    VerificationDecision.objects.filter(recommendation=rec).update(action_deadline=today - timedelta(days=80))

    for name in ("reopened", "reopened_closed", "closed", "closure"):
        rec = cases[name]
        to_audit(rec, employees.get(name, "emp"))
        refer(rec)
    council_decides(cases["reopened"], False, REOPEN_REASON)
    council_decides(cases["reopened_closed"], False, REOPEN_REASON_2)
    rec = cases["reopened_closed"]
    services.mark_implemented(rec, users["emp"])
    rec.refresh_from_db()
    services.review_implementation(rec, head, accept=True, notes="Done again")
    rec.refresh_from_db()
    refer(rec)
    council_decides(rec, True, "Closed")
    council_decides(cases["closed"], True, "Closed")

    rec = cases["insufficient"]
    to_audit(rec, "emp2")
    _verify(rec, audit, decision="insufficient", rejected_items="Invoices", rejection_reason="Missing",
                    required_action="Upload invoices", action_deadline=today + timedelta(days=12), criteria={})
    to_audit(cases["audit_wait"], "emp")

    # Finance, awaiting the department's response.
    pending = report("Payroll audit", finance, deadline_days=9)
    cases["response"] = case(pending, "Finance case payroll response")
    services.submit_report_to_department(pending, audit)

    # Engineering.
    eng_a = report("Engineering works audit", engineering)
    cases["eng_ratify"] = case(eng_a, "Engineering case ratification")
    through_council(eng_a, [cases["eng_ratify"]], eng=True)
    eng_b = report("Engineering equipment audit", engineering)
    cases["eng_response"] = case(eng_b, "Engineering case response")
    services.submit_report_to_department(eng_b, audit)

    for rec in cases.values():
        rec.refresh_from_db()
    cases["draft"] = draft
    reports = {"main": main, "pending": pending, "eng_ratify": eng_a, "eng_response": eng_b, "draft": draft_report}
    for rpt in reports.values():
        rpt.refresh_from_db()
    return muni, users, cases, reports
