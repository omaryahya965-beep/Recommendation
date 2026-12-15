"""QA round 3, final verification 3: the whole workflow with the four roles,
and the follow-up report agrees with the dashboard and analytics at every step.

report -> recommendation -> response -> audit review -> ratification -> plan
-> evidence -> head review -> Partial -> corrected -> Sufficient (all
criteria) -> Council close -> reopen -> resubmit -> close. A second case stays
overdue throughout, so "agrees" is checked on a non-zero overdue count too.
"""
from datetime import timedelta

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audits.models import Recommendation
from apps.core.testing import drive_to_in_progress, make_world
from apps.workflow.models import ActionPlan

S = Recommendation.Status
YES = dict.fromkeys(("executed", "approved", "applied", "effect", "sufficient", "sustained"), "yes")


class FullLifecycleConsistencyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.muni, self.dept, self.users, self.report, self.late = make_world()
        drive_to_in_progress(self.users, self.report, self.late)
        ActionPlan.objects.filter(recommendation=self.late).update(target_date=timezone.localdate() - timedelta(days=9))
        self.api = {role: APIClient() for role in ("audit", "head", "emp", "council")}
        for role, client in self.api.items():
            client.force_authenticate(self.users[role])

    def call(self, role, method, path, body=None, files=False):
        client = self.api[role]
        if method == "get":
            res = client.get(path)
        else:
            res = client.post(path, body or {}, format="multipart" if files else "json")
        self.assertLess(res.status_code, 300, (path, res.status_code, getattr(res, "data", None)))
        return res.data

    def agree(self, step):
        """Overdue / open / closed are the same in every view."""
        cache.clear()
        today = timezone.localdate()
        dashboard = self.call("audit", "get", "/api/dashboard/")
        analytics = self.call("audit", "get", "/api/analytics/")["totals"]
        followup = self.call(
            "audit", "post", "/api/followup-reports/preview/",
            {"period_start": str(today - timedelta(days=60)), "period_end": str(today)},
        )["snapshot"]["totals"]
        register = self.call("audit", "get", "/api/recommendations/?overdue=true&issued=true")["count"]
        overdue = {dashboard["action_center"]["overdue"]["count"], dashboard["stats"]["overdue"],
                   analytics["overdue"], followup["overdue"], register}
        self.assertEqual(len(overdue), 1, (step, overdue))
        self.assertEqual(analytics["closed"], followup["closed"], step)
        self.assertEqual(analytics["open"], followup["open_at_end"], step)

    def test_full_workflow(self):
        today = timezone.localdate()
        report = self.call("audit", "post", "/api/reports/", {
            "title": "Lifecycle audit", "department": self.dept.id, "engagement_type": "assurance",
            "response_deadline": str(today + timedelta(days=20)),
        })
        rec = self.call("audit", "post", "/api/recommendations/", {"report": report["id"], "text": "Lifecycle finding", "risk_level": "high"})
        rid, rpt = rec["id"], report["id"]
        base = f"/api/recommendations/{rid}/"
        self.agree("draft")
        self.call("audit", "post", f"/api/reports/{rpt}/submit-to-department/")
        self.agree("issued")
        self.call("head", "post", f"{base}respond/", {"decision": "agree", "justification": "We agree"})
        self.call("audit", "post", f"{base}review/", {"accept": True})
        self.call("audit", "post", f"/api/reports/{rpt}/submit-to-council/")
        self.call("council", "post", f"/api/reports/{rpt}/ratify/", {"notes": "Ratified"})
        self.agree("ratified")
        self.call("head", "post", f"{base}action-plan/", {
            "responsible_employee": self.users["emp"].id, "target_date": str(today + timedelta(days=30)),
            "steps": [{"title": "Step one"}],
        })
        self.call("audit", "post", f"{base}action-plan/review/", {"accept": True})
        self.agree("plan approved")
        step = self.call("emp", "get", base)["action_plan"]["steps"][0]["id"]
        self.call("emp", "post", f"{base}steps/{step}/progress/", {"is_done": True})
        self.call("emp", "post", f"{base}evidence/", {"file": SimpleUploadedFile("proof.pdf", b"%PDF-1.4 x"), "notes": "proof"}, files=True)
        self.call("emp", "post", f"{base}mark-implemented/")
        self.call("head", "post", f"{base}review-implementation/", {"accept": True})
        self.call("audit", "post", f"{base}verify/", {
            "decision": "partial", "rejected_items": "Annex", "rejection_reason": "Unsigned",
            "required_action": "Sign the annex", "action_deadline": str(today + timedelta(days=10)),
            "criteria": dict(YES, effect="no"),
        })
        self.agree("partial")
        self.call("emp", "post", f"{base}evidence/", {"file": SimpleUploadedFile("signed.pdf", b"%PDF-1.4 y"), "notes": "signed"}, files=True)
        self.call("emp", "post", f"{base}mark-implemented/")
        self.call("head", "post", f"{base}review-implementation/", {"accept": True})
        self.call("audit", "post", f"{base}verify/", {"decision": "sufficient", "criteria": YES, "send_to_council": True})
        self.agree("referred")
        self.call("council", "post", f"{base}council-closure/", {"accept": True, "notes": "Closed"})
        self.agree("closed")
        # Close -> reopen is not possible (closing is terminal); reopen on a second pass.
        self.assertEqual(Recommendation.objects.get(pk=rid).status, S.CLOSED)
        rec2 = self._second_case_to_council(today)
        base2 = f"/api/recommendations/{rec2}/"
        self.call("council", "post", f"{base2}council-closure/", {"accept": False, "notes": "Add the minutes"})
        self.agree("reopened")
        self.call("emp", "post", f"{base2}mark-implemented/")
        self.call("head", "post", f"{base2}review-implementation/", {"accept": True})
        self.call("audit", "post", f"{base2}verify/", {"decision": "sufficient", "criteria": YES, "send_to_council": True})
        self.call("council", "post", f"{base2}council-closure/", {"accept": True, "notes": "Closed again"})
        self.agree("closed again")
        detail = self.call("head", "get", base2)
        self.assertEqual([a["outcome"] for a in detail["approvals"] if a["approval_type"] == "closure_council"], ["reopened", "closed"])
        self.assertEqual(detail["workflow"]["completion"], 100)

    def _second_case_to_council(self, today):
        from apps.audits.models import AuditReport
        from apps.core.testing import finish_steps_and_evidence, submit_to_audit
        from apps.workflow import services

        report = AuditReport.objects.create(municipality=self.muni, department=self.dept, title="Second", engagement_type="assurance", created_by=self.users["audit"])
        rec = Recommendation.objects.create(report=report, text="Second finding", risk_level="low")
        drive_to_in_progress(self.users, report, rec)
        finish_steps_and_evidence(self.users, rec)
        submit_to_audit(self.users, rec)
        services.verify(rec, self.users["audit"], decision="sufficient", criteria=YES, referral=True)
        rec.refresh_from_db()
        services.submit_for_closure(rec, self.users["audit"])
        return rec.id
