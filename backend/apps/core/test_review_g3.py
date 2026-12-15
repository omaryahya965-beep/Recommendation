"""Review G3: correctness (findings 5, 7, 9, 13).

* 7: an employee's "reports by status" counted one report once per assigned
  case (DISTINCT does not apply inside COUNT), and the assistant's answer
  validator accepted the inflated number.
* 9: "approaching deadline" (insights, assistant tools) and "late in review"
  (analytics, follow-up) compared the plan date only. They now use the
  binding / held deadline of `apps.workflow.overdue`, like overdue. One
  fixture is checked across the dashboard, analytics, follow-up, register
  filter, reminders, insights and the assistant.
* 5: a verify request without the `criteria` key comes from a page loaded
  before the rule: a specific "page out of date, reload" error.
* 13: refusals name only a department or municipality the user cannot see,
  as a whole name; "financial risk" is not the Finance department.
"""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.ai.services.assistant import deterministic
from apps.ai.services.assistant import facts as F
from apps.ai.services.assistant.tools import tool_get_approaching_deadlines, tool_get_portfolio
from apps.ai.services.assistant.validation import validate_answer
from apps.ai.services.trend_analyzer import compute_insight_buckets
from apps.audits.models import Recommendation
from apps.core.testing import make_world, plan_data
from apps.followup.services import build_followup_snapshot
from apps.notifications.services import _cases as reminder_cases
from apps.organizations.models import Department, Municipality
from apps.workflow import services
from apps.workflow.models import ActionPlan, VerificationDecision
from apps.workflow.presentation import annotate_workflow
from apps.core.permissions import scope_recommendations

S = Recommendation.Status


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def build_portfolio(users, report, n):
    """`n` cases of one report, all in progress, assigned to users["emp"]."""
    recs = [
        Recommendation.objects.create(report=report, text=f"Case {i} title\nbody", risk_level="medium")
        for i in range(n)
    ]
    services.submit_report_to_department(report, users["audit"])
    for rec in recs:
        rec.refresh_from_db()
        services.submit_response(rec, users["head"], decision="agree")
        services.review_response(rec, users["audit"], accept=True)
    services.submit_report_to_council(report, users["audit"])
    services.ratify_report(report, users["council"])
    for rec in recs:
        rec.refresh_from_db()
        services.submit_action_plan(rec, users["head"], plan_data(users))
        rec.refresh_from_db()
        services.review_action_plan(rec, users["audit"], approve=True)
        rec.refresh_from_db()
    return recs


def to_verification(users, rec):
    for step in rec.action_plan.steps.order_by("order"):
        services.update_step_progress(rec, step, users["emp"], is_done=True)
    from django.core.files.uploadedfile import SimpleUploadedFile

    services.add_evidence(rec, users["emp"], file=SimpleUploadedFile("p.pdf", b"%PDF-1.4"), notes="n")
    services.mark_implemented(rec, users["emp"])
    rec.refresh_from_db()
    services.review_implementation(rec, users["head"], accept=True, notes="ok")
    rec.refresh_from_db()


class EmployeeReportCountTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        self.rec.delete()
        self.recs = build_portfolio(self.users, self.report, 3)

    def test_one_report_with_three_assigned_cases_counts_once(self):
        agg = F.aggregates(self.users["emp"])
        self.assertEqual(agg["reports_total"], 1)
        self.assertEqual(agg["reports_by_status"], {"ratified": 1})
        self.assertEqual(agg["reports_ratified"], 1)

    def test_validator_compares_against_the_real_count(self):
        problems, _ = validate_answer(self.users["emp"], "You have 3 ratified reports.")
        self.assertTrue(any(p.kind == "wrong_count" for p in problems), problems)
        problems, _ = validate_answer(self.users["emp"], "You have 1 ratified report.")
        self.assertFalse([p for p in problems if p.kind == "wrong_count"], problems)


class SharedDeadlineDefinitionTests(TestCase):
    """One fixture, every consumer.

    A: in progress, plan in 5 days          -> approaching
    B: waiting on audit, plan in 3 days     -> nothing (audit owns it)
    C: partial, plan 20 days ago, audit deadline in 10 days -> approaching, not overdue
    D: resubmitted after partial, audit deadline passed, plan in 30 days -> late in review
    E: in progress, plan 4 days ago         -> overdue
    """

    def setUp(self):
        cache.clear()
        self.muni, self.dept, self.users, self.report, rec = make_world()
        rec.delete()
        self.today = timezone.localdate()
        a, b, c, d, e = build_portfolio(self.users, self.report, 5)
        self.ids = {"A": a.id, "B": b.id, "C": c.id, "D": d.id, "E": e.id}
        day = lambda n: self.today + timedelta(days=n)  # noqa: E731

        ActionPlan.objects.filter(recommendation=a).update(target_date=day(5))
        to_verification(self.users, b)
        ActionPlan.objects.filter(recommendation=b).update(target_date=day(3))
        to_verification(self.users, c)
        services.verify(c, self.users["audit"], decision="partial", rejected_items="x", rejection_reason="y",
                        required_action="z", action_deadline=day(10))
        ActionPlan.objects.filter(recommendation=c).update(target_date=day(-20))
        to_verification(self.users, d)
        services.verify(d, self.users["audit"], decision="partial", rejected_items="x", rejection_reason="y",
                        required_action="z", action_deadline=day(2))
        d.refresh_from_db()
        services.mark_implemented(d, self.users["emp"])
        d.refresh_from_db()
        services.review_implementation(d, self.users["head"], accept=True, notes="again")
        VerificationDecision.objects.filter(recommendation=d).update(action_deadline=day(-6))
        ActionPlan.objects.filter(recommendation=d).update(target_date=day(30))
        ActionPlan.objects.filter(recommendation=e).update(target_date=day(-4))

    def name(self, ids):
        reverse = {v: k for k, v in self.ids.items()}
        return sorted(reverse[i] for i in ids)

    def test_statuses_of_the_fixture(self):
        status = {k: Recommendation.objects.get(pk=v).status for k, v in self.ids.items()}
        self.assertEqual(status, {"A": S.IN_PROGRESS, "B": S.SUBMITTED_FOR_VERIFICATION, "C": S.PARTIAL,
                                  "D": S.SUBMITTED_FOR_VERIFICATION, "E": S.IN_PROGRESS})

    def test_overdue_is_the_same_everywhere(self):
        audit = client_for(self.users["audit"])
        dashboard = audit.get("/api/dashboard/").data
        analytics = audit.get("/api/analytics/").data
        followup = build_followup_snapshot(self.muni, self.today - timedelta(days=30), self.today)
        register = audit.get("/api/recommendations/?overdue=true").data
        reminders = [rec.id for rec, anchor, deadline in reminder_cases(self.muni)
                     if anchor != "response" and deadline < self.today]
        qs = annotate_workflow(scope_recommendations(Recommendation.objects.all(), self.users["audit"]))
        insights = compute_insight_buckets(qs, None)
        self.assertEqual(dashboard["action_center"]["overdue"]["count"], 1)
        self.assertEqual(analytics["totals"]["overdue"], 1)
        self.assertEqual(followup["totals"]["overdue"], 1)
        self.assertEqual(self.name([row["id"] for row in register["results"]]), ["E"])
        self.assertEqual(self.name(reminders), ["E"])
        self.assertEqual(insights["overdue"]["count"], 1)
        self.assertEqual(F.aggregates(self.users["audit"])["overdue"], 1)

    def test_approaching_uses_the_binding_deadline(self):
        expected = ["A", "C"]
        self.assertEqual(self.name([r["id"] for r in tool_get_approaching_deadlines(self.users["audit"])]), expected)
        portfolio = tool_get_portfolio(self.users["audit"])
        self.assertEqual(self.name([r["id"] for r in portfolio["approaching_deadline"]["items"]]), expected)
        qs = annotate_workflow(scope_recommendations(Recommendation.objects.all(), self.users["audit"]))
        insights = compute_insight_buckets(qs, None)
        self.assertEqual(self.name([r["id"] for r in insights["approaching_deadline"]["items"]]), expected)

    def test_late_in_review_uses_the_held_deadline(self):
        analytics = client_for(self.users["audit"]).get("/api/analytics/").data
        followup = build_followup_snapshot(self.muni, self.today - timedelta(days=30), self.today)
        self.assertEqual(analytics["totals"]["late_in_review"], 1)
        self.assertEqual(followup["totals"]["late_in_review"], 1)
        late = [item["id"] for item in followup["items"] if item["late_in_review"]]
        self.assertEqual(self.name(late), ["D"])


class MissingCriteriaKeyTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, rec = make_world()
        rec.delete()
        (self.rec,) = build_portfolio(self.users, self.report, 1)
        to_verification(self.users, self.rec)

    def test_a_verify_without_the_criteria_key_asks_to_reload(self):
        res = client_for(self.users["audit"]).post(
            f"/api/recommendations/{self.rec.id}/verify/", {"decision": "sufficient", "notes": ""}, format="json"
        )
        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["code"], "client_out_of_date")
        self.assertEqual(Recommendation.objects.get(pk=self.rec.pk).status, S.SUBMITTED_FOR_VERIFICATION)

    def test_an_empty_criteria_object_is_still_criteria_unanswered(self):
        res = client_for(self.users["audit"]).post(
            f"/api/recommendations/{self.rec.id}/verify/",
            {"decision": "sufficient", "criteria": {}}, format="json",
        )
        self.assertEqual(res.data["code"], "criteria_unanswered")


class ScopeRefusalTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        Department.objects.create(municipality=self.muni, name="دائرة الشؤون المالية والإدارية الأخرى")
        Municipality.objects.create(name="Nablus Municipality")

    def refused(self, user, message, lang="en"):
        result = deterministic._out_of_scope(user, message, lang)
        return result["intent"] if result else None

    def test_legitimate_questions_are_not_refused(self):
        head = self.users["head"]  # Finance
        for message in (
            "What is the financial risk of my open recommendations?",
            "Show the finance department's recommendations",
            "What are the Finance recommendations that are overdue?",
            "Which cases have a financial impact?",
            "ما المخاطر المالية في توصياتي؟",
        ):
            self.assertIsNone(self.refused(head, message), message)
        # Audit sees the whole municipality: no department refusal at all.
        self.assertIsNone(self.refused(self.users["audit"], "Engineering recommendations"))

    def test_another_department_or_municipality_is_refused(self):
        head = self.users["head"]  # Finance; Engineering is another department
        self.assertEqual(self.refused(head, "What are the open recommendations of Engineering?"), "refused:department")
        self.assertEqual(self.refused(head, "Show the engineering department's cases"), "refused:department")
        self.assertEqual(self.refused(head, "How many cases are in Nablus Municipality?"), "refused:place")
        self.assertEqual(self.refused(head, "What about Ramallah?"), "refused:place")
