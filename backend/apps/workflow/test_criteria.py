"""QA round 3, D19: "Sufficient" and a closure referral need the six criteria.

Live, a Sufficient verification with a closure referral was accepted with
every criterion unassessed and no notes: the six-question checklist only
existed in the browser. The server now requires the answers on every NEW
verification; verifications recorded before the rule are not invalidated.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.audits.models import Recommendation
from apps.core.models import AuditTrail
from apps.core.testing import drive_to_in_progress, finish_steps_and_evidence, make_world, submit_to_audit
from apps.workflow import services
from apps.workflow.criteria import CRITERIA
from apps.workflow.models import VerificationDecision

S = Recommendation.Status
ALL_YES = {key: "yes" for key in CRITERIA}


class CriteriaTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        drive_to_in_progress(self.users, self.report, self.rec)
        finish_steps_and_evidence(self.users, self.rec)
        submit_to_audit(self.users, self.rec)
        self.api = APIClient()
        self.api.force_authenticate(self.users["audit"])

    def verify(self, **body):
        return self.api.post(f"/api/recommendations/{self.rec.id}/verify/", body, format="json")

    def status(self):
        return Recommendation.objects.get(pk=self.rec.pk).status

    def test_sufficient_and_referral_with_nothing_assessed_is_refused(self):
        # G3: an explicit empty object (no key at all is `client_out_of_date`).
        res = self.verify(decision="sufficient", notes="", criteria={}, send_to_council=True)
        self.assertEqual(res.status_code, 409, res.data)
        self.assertEqual(res.data["code"], "criteria_unanswered")
        self.assertEqual(res.data["params"]["criteria"], list(CRITERIA))
        self.assertEqual(self.status(), S.SUBMITTED_FOR_VERIFICATION)
        self.assertFalse(VerificationDecision.objects.filter(recommendation=self.rec).exists())

    def test_sufficient_names_the_unanswered_criteria(self):
        criteria = dict(ALL_YES, applied="na")
        del criteria["sustained"]
        res = self.verify(decision="sufficient", criteria=criteria)
        self.assertEqual(res.status_code, 409)
        # G1: "na" and missing are both "not yes".
        self.assertEqual(res.data["code"], "sufficient_criteria_not_met")
        self.assertEqual(res.data["params"]["criteria"], ["applied", "sustained"])

    def test_referral_needs_every_criterion_yes(self):
        res = self.verify(decision="sufficient", criteria=dict(ALL_YES, effect="no"), send_to_council=True)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "sufficient_criteria_not_met")
        self.assertEqual(res.data["params"]["criteria"], ["effect"])
        self.assertEqual(self.status(), S.SUBMITTED_FOR_VERIFICATION)

    def test_all_yes_referral_goes_to_the_council_and_records_the_answers(self):
        res = self.verify(decision="sufficient", criteria=ALL_YES, send_to_council=True)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.PENDING_CLOSURE_COUNCIL)
        entry = AuditTrail.objects.get(recommendation=self.rec, action="verified_sufficient")
        self.assertEqual(entry.metadata["criteria"], ALL_YES)

    def test_sufficient_with_a_no_cannot_be_referred_later(self):
        """Pre-G1 data: a "no" recorded on a Sufficient decision still blocks
        the referral (the case leaves through return_to_verification)."""
        services.verify(self.rec, self.users["audit"], decision="sufficient", notes="old rule")
        entry = AuditTrail.objects.get(recommendation=self.rec, action="verified_sufficient")
        AuditTrail.objects.filter(pk=entry.pk).update(metadata=dict(entry.metadata, criteria=dict(ALL_YES, sustained="no")))
        self.assertEqual(self.status(), S.CLOSURE_REVIEW)
        detail = self.api.get(f"/api/recommendations/{self.rec.id}/").data
        action = next(a for a in detail["workflow"]["available_actions"] if a["id"] == "submit_for_closure")
        self.assertFalse(action["enabled"])
        self.assertEqual(action["blockers"][0], {"code": "closure_criteria_not_met", "params": {"criteria": ["sustained"]}})
        res = self.api.post(f"/api/recommendations/{self.rec.id}/submit-for-closure/", {"notes": "x"}, format="json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "closure_criteria_not_met")
        self.assertEqual(self.status(), S.CLOSURE_REVIEW)

    def test_all_yes_then_separate_referral(self):
        self.assertEqual(self.verify(decision="sufficient", criteria=ALL_YES).status_code, 200)
        res = self.api.post(f"/api/recommendations/{self.rec.id}/submit-for-closure/", {"notes": "ok"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.PENDING_CLOSURE_COUNCIL)

    def test_partial_keeps_its_own_rules(self):
        res = self.verify(decision="partial", criteria=dict(ALL_YES, effect="no"))
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["code"], "verification_fields_required")
        res = self.verify(
            decision="partial", rejected_items="steps 2", rejection_reason="unsigned",
            required_action="sign", action_deadline="2099-01-01",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.status(), S.PARTIAL)

    def test_unknown_answer_is_a_validation_error(self):
        res = self.verify(decision="sufficient", criteria=dict(ALL_YES, executed="maybe"))
        self.assertEqual(res.status_code, 400)

    def test_verification_recorded_before_the_rule_still_refers(self):
        """Not retroactive: a sufficient decision with no recorded answers
        (made before D19) can still be referred to the council."""
        services.verify(self.rec, self.users["audit"], decision="sufficient", notes="legacy")
        res = self.api.post(f"/api/recommendations/{self.rec.id}/submit-for-closure/", {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
