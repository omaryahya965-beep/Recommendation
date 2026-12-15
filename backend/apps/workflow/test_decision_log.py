"""QA round 3, D26 and D3: decisions as they really happened.

D26: after a Council reopen the case still said the Council had approved
closure; a council closure record on an open case is a reopen.
D3: the Decisions panel said "no decisions" after an audit return, because
returns are not approval records.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.audits.models import Recommendation
from apps.core.testing import (
    close_via_council,
    drive_to_in_progress,
    finish_steps_and_evidence,
    make_world,
    submit_to_audit,
)
from apps.workflow import services

S = Recommendation.Status


class DecisionLogTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        self.api = APIClient()

    def detail(self, role="audit"):
        self.api.force_authenticate(self.users[role])
        res = self.api.get(f"/api/recommendations/{self.rec.id}/")
        self.assertEqual(res.status_code, 200)
        return res.data

    def council_outcomes(self, data):
        return [
            item["outcome"] for item in data["approvals"] if item["approval_type"] == "closure_council"
        ]

    def test_close_reopen_resubmit_close(self):
        drive_to_in_progress(self.users, self.report, self.rec)
        finish_steps_and_evidence(self.users, self.rec)
        submit_to_audit(self.users, self.rec)
        services.verify(self.rec, self.users["audit"], decision="sufficient")
        self.rec.refresh_from_db()
        services.submit_for_closure(self.rec, self.users["audit"])
        self.rec.refresh_from_db()
        services.council_closure(self.rec, self.users["council"], accept=False, notes="Attach the signed minutes")
        self.rec.refresh_from_db()

        for role in ("audit", "head", "emp", "council"):
            with self.subTest(after="reopen", role=role):
                data = self.detail(role)
                self.assertEqual(data["status"], S.REOPENED)
                self.assertEqual(self.council_outcomes(data), ["reopened"])
                latest = data["decisions"][0]
                self.assertEqual((latest["kind"], latest["outcome"]), ("closure_council", "reopened"))
                self.assertEqual(latest["notes"], "Attach the signed minutes")

        submit_to_audit(self.users, self.rec)
        close_via_council(self.users, self.rec, notes="Closed")
        data = self.detail()
        self.assertEqual(data["status"], S.CLOSED)
        self.assertEqual(self.council_outcomes(data), ["reopened", "closed"])
        self.assertEqual([(d["kind"], d["outcome"]) for d in data["decisions"][:1]], [("closure_council", "closed")])

    def test_audit_returns_are_decisions(self):
        services.submit_report_to_department(self.report, self.users["audit"])
        self.rec.refresh_from_db()
        services.submit_response(self.rec, self.users["head"], decision="agree", justification="ok")
        self.rec.refresh_from_db()
        services.review_response(self.rec, self.users["audit"], accept=False, notes="Name the owner")
        data = self.detail("head")
        self.assertEqual(data["approvals"], [])
        self.assertEqual(len(data["decisions"]), 1)
        item = data["decisions"][0]
        self.assertEqual((item["kind"], item["outcome"], item["notes"]), ("response_review", "returned", "Name the owner"))
        self.assertEqual(item["by_role"], "audit")

    def test_partial_verification_is_a_return(self):
        drive_to_in_progress(self.users, self.report, self.rec)
        finish_steps_and_evidence(self.users, self.rec)
        submit_to_audit(self.users, self.rec)
        services.verify(
            self.rec, self.users["audit"], decision="partial", rejected_items="Q3 report",
            rejection_reason="unsigned", required_action="sign it", action_deadline=self.rec.action_plan.target_date,
        )
        kinds = [(d["kind"], d["outcome"]) for d in self.detail()["decisions"]]
        self.assertEqual(kinds[0], ("verification", "partial"))


class CompletionTests(TestCase):
    """D26: completion is recomputed from the real state after a reopen."""

    def test_reopen_is_not_complete_until_resubmitted(self):
        muni, dept, users, report, rec = make_world()
        drive_to_in_progress(users, report, rec)
        finish_steps_and_evidence(users, rec)
        api = APIClient()
        api.force_authenticate(users["head"])

        def completion():
            return api.get(f"/api/recommendations/{rec.id}/").data["workflow"]["completion"]

        self.assertEqual(completion(), 100)
        submit_to_audit(users, rec)
        services.verify(rec, users["audit"], decision="sufficient")
        rec.refresh_from_db()
        services.submit_for_closure(rec, users["audit"])
        rec.refresh_from_db()
        services.council_closure(rec, users["council"], accept=False, notes="More")
        rec.refresh_from_db()
        self.assertEqual(completion(), 67)  # two steps done + one open request
        services.mark_implemented(rec, users["emp"])
        self.assertEqual(completion(), 100)
        rec.refresh_from_db()
        services.review_implementation(rec, users["head"], accept=True, notes="")
        rec.refresh_from_db()
        close_via_council(users, rec)
        self.assertEqual(completion(), 100)
