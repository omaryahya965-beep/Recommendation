"""BUG-19: the register search understands case and report references."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.audits.models import Recommendation
from apps.core.testing import make_world


class ReferenceSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        self.other = Recommendation.objects.create(report=self.report, text="Unrelated finding", risk_level="low")
        self.client = APIClient()
        self.client.force_authenticate(self.users["audit"])

    def ids(self, term):
        res = self.client.get("/api/recommendations/", {"search": term})
        self.assertEqual(res.status_code, 200)
        return {row["id"] for row in res.json()["results"]}

    def test_case_reference_forms(self):
        for term in (f"REC-{self.rec.id:04d}", f"REC-{self.rec.id}", f"rec{self.rec.id}", f" REC-{self.rec.id:04d} "):
            self.assertEqual(self.ids(term), {self.rec.id}, term)
        # A bare number names the case and still searches the words.
        self.assertIn(self.rec.id, self.ids(str(self.rec.id)))

    def test_report_reference(self):
        self.assertEqual(self.ids(f"RPT-{self.report.id:04d}"), {self.rec.id, self.other.id})

    def test_words_still_work(self):
        self.assertEqual(self.ids("Unrelated"), {self.other.id})

    def test_scoping_still_applies(self):
        c = APIClient()
        c.force_authenticate(self.users["other_head"])
        res = c.get("/api/recommendations/", {"search": f"REC-{self.rec.id:04d}"})
        self.assertEqual(res.json()["count"], 0)


class ExactReferenceTests(TestCase):
    """QA round 3, D20: "RPT-5" matched RPT-0045 and RPT-0035. A reference or a
    bare number is an exact id; only words match partially."""

    def setUp(self):
        from apps.audits.models import AuditReport, Recommendation
        from apps.core.testing import make_world

        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        AuditReport.objects.filter(pk=self.report.pk).update(status=AuditReport.Status.RATIFIED)
        Recommendation.objects.filter(pk=self.rec.pk).update(status="in_progress")
        self.decoy = Recommendation.objects.create(
            report=self.report, text=f"Finding number {self.rec.id}5 and {self.rec.id}", risk_level="low", status="in_progress"
        )
        self.api = APIClient()
        self.api.force_authenticate(self.users["audit"])

    def ids(self, term):
        res = self.api.get("/api/recommendations/", {"search": term})
        return {row["id"] for row in res.json()["results"]}

    def test_bare_number_and_reference_are_exact(self):
        for term in (str(self.rec.id), f"REC-{self.rec.id}", f"REC-{self.rec.id:04d}"):
            with self.subTest(term=term):
                self.assertEqual(self.ids(term), {self.rec.id})

    def test_words_still_match_partially(self):
        self.assertEqual(self.ids("Finding numb"), {self.decoy.id})
