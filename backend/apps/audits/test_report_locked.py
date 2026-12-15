"""QA round 3, D21: adding a recommendation to a sent or ratified report is
refused with a named reason, not "invalid value"."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.audits.models import AuditReport
from apps.core.testing import make_world


class ReportLockedTests(TestCase):
    def setUp(self):
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        self.api = APIClient()
        self.api.force_authenticate(self.users["audit"])

    def post(self, **body):
        return self.api.post("/api/recommendations/", {"report": self.report.id, "text": "New", "risk_level": "low", **body}, format="json")

    def test_ratified_report_is_locked(self):
        for status in (AuditReport.Status.RATIFIED, AuditReport.Status.PENDING_RESPONSE):
            with self.subTest(status=status):
                AuditReport.objects.filter(pk=self.report.pk).update(status=status)
                res = self.post()
                self.assertEqual(res.status_code, 400)
                self.assertEqual(res.data["field_codes"]["report"], ["report_locked"])

    def test_priority_out_of_range_names_the_bound(self):
        res = self.post(priority_score=101)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["field_codes"]["priority_score"], ["max_value"])
        res = self.post(priority_score=-5)
        self.assertEqual(res.data["field_codes"]["priority_score"], ["min_value"])

    def test_blank_text_is_blank(self):
        res = self.post(text="   ")
        self.assertEqual(res.status_code, 400)
        self.assertIn(res.data["field_codes"]["text"][0], ("blank", "required"))
