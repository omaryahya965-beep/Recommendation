"""QA round 3, D12/D29 and the failed-login note.

D12: every API response carries a strict Content-Security-Policy and the
basic security headers. D29: the admin path comes from DJANGO_ADMIN_PATH
(default unchanged). A wrong password is a 401 with no tokens (the "surprise
sign-in" during the live failed-login test was browser autofill).
"""
import importlib

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import clear_url_caches
from rest_framework.test import APIClient

from apps.core.security import API_CSP
from apps.core.testing import make_world


class ApiSecurityHeadersTests(TestCase):
    def test_api_responses_carry_the_headers(self):
        muni, dept, users, report, rec = make_world()
        api = APIClient()
        for response in (api.get("/api/health/"), api.get("/api/recommendations/")):
            with self.subTest(status=response.status_code):
                self.assertEqual(response["Content-Security-Policy"], API_CSP)
                self.assertIn("frame-ancestors 'none'", response["Content-Security-Policy"])
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response["Referrer-Policy"], "strict-origin-when-cross-origin")
                self.assertEqual(response["X-Frame-Options"], "DENY")
        api.force_authenticate(users["audit"])
        self.assertEqual(api.get("/api/dashboard/")["Content-Security-Policy"], API_CSP)

    def test_local_files_keep_their_own_sandbox_policy(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.workflow.models import Evidence

        muni, dept, users, report, rec = make_world()
        evidence = Evidence.objects.create(
            recommendation=rec, file=SimpleUploadedFile("p.pdf", b"%PDF-1.4"), uploaded_by=users["emp"]
        )
        api = APIClient()
        api.force_authenticate(users["audit"])
        self.assertEqual(api.get(f"/api/evidence/{evidence.id}/download/")["Content-Security-Policy"], "sandbox")


class AdminPathTests(TestCase):
    def reload(self):
        import config.urls

        clear_url_caches()
        importlib.reload(config.urls)

    def tearDown(self):
        self.reload()

    def test_default_is_unchanged(self):
        self.assertEqual(settings.ADMIN_URL_PATH, "admin/")
        self.assertIn(self.client.get("/admin/login/").status_code, (200, 302))

    def test_configured_path_moves_the_admin(self):
        with override_settings(ADMIN_URL_PATH="staff-7f3a/"):
            self.reload()
            self.assertIn(self.client.get("/staff-7f3a/login/").status_code, (200, 302))
            self.assertEqual(self.client.get("/admin/login/").status_code, 404)


class WrongPasswordTests(TestCase):
    def test_wrong_password_is_401_without_tokens(self):
        make_world()
        res = APIClient().post("/api/auth/login/", {"username": "aud", "password": "not-the-password"}, format="json")
        self.assertEqual(res.status_code, 401)
        self.assertNotIn("access", res.data)
        self.assertNotIn("refresh", res.data)
