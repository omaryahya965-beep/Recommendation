"""Review finding 1 (G1): no case may be stuck in closure review.

Before G1, "Sufficient" accepted a "No" answer, the case moved to
closure_review, and the referral was then refused because a criterion was
not met. closure_review had one exit (the referral), so the case could never
move again. Now:

* "Sufficient" needs all six criteria answered "yes" (new verifications);
  any "no" or "na" is refused, naming the failing criteria, and the auditor
  records Partial or Insufficient instead;
* audit can always send a case in closure review back to verification, with
  a reason (`return_to_verification`), so there is no state without an exit;
* a Sufficient verification recorded before the rule (no stored answers)
  still refers normally.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.audits.models import Recommendation
from apps.core.models import AuditTrail
from apps.core.testing import drive_to_in_progress, finish_steps_and_evidence, make_world, submit_to_audit
from apps.workflow import services
from apps.workflow.criteria import CRITERIA
from apps.workflow.transitions import ALLOWED_TRANSITIONS

S = Recommendation.Status
ALL_YES = {key: "yes" for key in CRITERIA}


class ClosureExitTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        drive_to_in_progress(self.users, self.report, self.rec)
        finish_steps_and_evidence(self.users, self.rec)
        submit_to_audit(self.users, self.rec)
        self.api = APIClient()
        self.api.force_authenticate(self.users["audit"])

    def url(self, action=""):
        return f"/api/recommendations/{self.rec.id}/{action}"

    def status(self):
        return Recommendation.objects.get(pk=self.rec.pk).status

    def actions(self):
        detail = self.api.get(self.url()).data
        return {a["id"]: a for a in detail["workflow"]["available_actions"]}

    def test_sufficient_with_a_no_is_refused_and_names_the_criteria(self):
        res = self.api.post(self.url("verify/"), {
            "decision": "sufficient", "criteria": dict(ALL_YES, sustained="no", effect="na"),
        }, format="json")
        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["code"], "sufficient_criteria_not_met")
        self.assertEqual(res.data["params"]["criteria"], ["effect", "sustained"])
        self.assertEqual(self.status(), S.SUBMITTED_FOR_VERIFICATION)

    def test_a_no_answer_goes_through_partial_instead(self):
        res = self.api.post(self.url("verify/"), {
            "decision": "partial", "criteria": dict(ALL_YES, sustained="no"),
            "rejected_items": "step 3", "rejection_reason": "not sustained",
            "required_action": "show three months of records", "action_deadline": "2099-01-01",
        }, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.PARTIAL)

    def test_every_non_final_status_has_an_exit(self):
        for status in S.values:
            if status == S.CLOSED:
                continue
            self.assertTrue(ALLOWED_TRANSITIONS.get(status), f"{status} has no exit")

    def test_closure_review_can_go_back_to_verification_with_a_reason(self):
        self.assertEqual(self.api.post(self.url("verify/"), {"decision": "sufficient", "criteria": ALL_YES},
                                       format="json").status_code, 200)
        self.assertEqual(self.status(), S.CLOSURE_REVIEW)
        self.assertTrue(self.actions()["return_to_verification"]["enabled"])

        res = self.api.post(self.url("return-to-verification/"), {"notes": "  "}, format="json")
        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["code"], "return_notes_required")
        self.assertEqual(self.status(), S.CLOSURE_REVIEW)

        res = self.api.post(self.url("return-to-verification/"), {"notes": "Recheck the sustainment"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.SUBMITTED_FOR_VERIFICATION)
        entry = AuditTrail.objects.get(recommendation=self.rec, action="returned_to_verification")
        self.assertEqual(entry.metadata["notes"], "Recheck the sustainment")
        # ...and it can be verified again (Partial here).
        self.assertTrue(self.actions()["verify"]["enabled"])

    def test_only_audit_may_return_to_verification(self):
        self.api.post(self.url("verify/"), {"decision": "sufficient", "criteria": ALL_YES}, format="json")
        for role in ("head", "emp", "council"):
            other = APIClient()
            other.force_authenticate(self.users[role])
            res = other.post(self.url("return-to-verification/"), {"notes": "x"}, format="json")
            self.assertIn(res.status_code, (403, 404), role)
        self.assertEqual(self.status(), S.CLOSURE_REVIEW)

    def test_return_is_refused_outside_closure_review(self):
        res = self.api.post(self.url("return-to-verification/"), {"notes": "x"}, format="json")
        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["code"], "not_in_closure_review")

    def test_legacy_closure_review_with_a_recorded_no_can_leave(self):
        """A case that reached closure review with a "no" under the old rule
        (possible only on data written before G1) leaves through the valve."""
        services.verify(self.rec, self.users["audit"], decision="sufficient", notes="old rule")
        entry = AuditTrail.objects.get(recommendation=self.rec, action="verified_sufficient")
        entry.metadata = dict(entry.metadata, criteria=dict(ALL_YES, effect="no"))
        AuditTrail.objects.filter(pk=entry.pk).update(metadata=entry.metadata)
        self.assertFalse(self.actions()["submit_for_closure"]["enabled"])
        res = self.api.post(self.url("return-to-verification/"), {"notes": "criteria not met"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.SUBMITTED_FOR_VERIFICATION)

    def test_pre_rule_sufficient_without_answers_still_refers(self):
        services.verify(self.rec, self.users["audit"], decision="sufficient", notes="legacy")
        self.assertTrue(self.actions()["submit_for_closure"]["enabled"])
        res = self.api.post(self.url("submit-for-closure/"), {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.PENDING_CLOSURE_COUNCIL)
