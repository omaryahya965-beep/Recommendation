"""QA round 3, D22: legacy evidence files open through the authorised path.

Live, old evidence of REC-0049 opened to Cloudinary's raw JSON "Resource not
found". Those files were uploaded before S6 with the public `upload` type,
but the authorised download always signed a link for `type=private`. The
signed link now uses the asset's real delivery type (still a signed,
expiring API link, never the permanent CDN URL); a file that really is
missing returns a translated "file unavailable" error instead of a link to
Cloudinary's error page. Cloudinary is mocked: nothing here reaches it.
"""
import json
from io import StringIO
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.test_secure_media import FakeCloudinary
from apps.core.testing import make_world
from apps.workflow.models import Evidence

LEGACY = "evidence/2026/10/legacy-proof.pdf"
PRIVATE = "evidence/2026/10/private-proof.pdf"
GONE = "evidence/2026/10/gone-proof.pdf"


class LegacyDeliveryTests(TestCase):
    def setUp(self):
        import cloudinary

        cache.clear()
        cloudinary.config(cloud_name="demo", api_key="123", api_secret="abc", secure=True)
        self.fake = FakeCloudinary({LEGACY: "upload", PRIVATE: "private"})

    def serve(self, name, params=None):
        from apps.core.cloudinary_storage import CloudinaryMediaStorage
        from apps.core.media_views import serve_protected_file

        with mock.patch("apps.core.cloudinary_storage.configure_cloudinary"), mock.patch(
            "cloudinary.api.resource", side_effect=self.fake.resource
        ):
            field_file = SimpleNamespace(storage=CloudinaryMediaStorage(), name=name)
            return serve_protected_file(field_file, SimpleNamespace(query_params=params or {"link": "1"}))

    def link(self, name):
        response = self.serve(name)
        self.assertEqual(response.status_code, 200, response.content)
        url = json.loads(response.content)["url"]
        return url, parse_qs(urlparse(url).query)

    def test_legacy_public_file_gets_a_signed_link_for_its_real_type(self):
        url, query = self.link(LEGACY)
        self.assertIn("api.cloudinary.com/v1_1/demo/raw/download", url)
        self.assertEqual(query["type"], ["upload"])
        self.assertIn("signature", query)
        self.assertIn("expires_at", query)
        self.assertNotIn("res.cloudinary.com", url)  # never the permanent CDN URL

    def test_private_file_keeps_the_private_link(self):
        _url, query = self.link(PRIVATE)
        self.assertEqual(query["type"], ["private"])

    def test_missing_file_is_a_translated_error_not_a_cloudinary_page(self):
        response = self.serve(GONE)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(json.loads(response.content)["code"], "file_unavailable")
        response = self.serve(GONE, {})
        self.assertEqual(response.status_code, 404)  # no redirect to Cloudinary either

    def test_lookup_failure_is_temporarily_unavailable(self):
        """Round 3 signed for the configured type on a failed lookup, which
        broke legacy public files during a rate limit; G2 says "try again"."""
        from apps.core.cloudinary_storage import CloudinaryMediaStorage
        from apps.core.media_views import serve_protected_file

        with mock.patch("apps.core.cloudinary_storage.configure_cloudinary"), mock.patch(
            "cloudinary.api.resource", side_effect=Exception("Rate Limit Exceeded")
        ):
            field_file = SimpleNamespace(storage=CloudinaryMediaStorage(), name=PRIVATE)
            response = serve_protected_file(field_file, SimpleNamespace(query_params={"link": "1"}))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.content)["code"], "file_temporarily_unavailable")


class LocalMissingFileTests(TestCase):
    def test_missing_local_file_is_file_unavailable(self):
        muni, dept, users, report, rec = make_world()
        evidence = Evidence.objects.create(recommendation=rec, file="evidence/never-stored.pdf", uploaded_by=users["emp"])
        api = APIClient()
        api.force_authenticate(users["audit"])
        res = api.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()["code"], "file_unavailable")

    def test_present_local_file_still_streams(self):
        muni, dept, users, report, rec = make_world()
        evidence = Evidence.objects.create(
            recommendation=rec, file=SimpleUploadedFile("here.pdf", b"%PDF-1.4 here"), uploaded_by=users["emp"]
        )
        api = APIClient()
        api.force_authenticate(users["audit"])
        res = api.get(f"/api/evidence/{evidence.id}/download/")
        self.assertEqual(res.status_code, 200)


class SecureMediaReportTests(TestCase):
    def test_dry_run_reports_each_file_with_existence_and_type(self):
        muni, dept, users, report, rec = make_world()
        for name in (LEGACY, PRIVATE, GONE):
            Evidence.objects.create(recommendation=rec, file=name, uploaded_by=users["emp"])
        fake = FakeCloudinary({LEGACY: "upload", PRIVATE: "private"})
        out = StringIO()
        with mock.patch("apps.core.media_views.cloudinary_ready", return_value=True), mock.patch(
            "apps.core.management.commands.secure_media.configure_cloudinary"
        ), mock.patch("cloudinary.api.resource", side_effect=fake.resource):
            call_command("secure_media", "--dry-run", stdout=out, stderr=out)
        text = out.getvalue()
        self.assertIn(f"exists  public (upload)  raw:{LEGACY}", text)
        self.assertIn(f"exists  private  raw:{PRIVATE}", text)
        self.assertIn(f"MISSING  raw:{GONE}", text)
        self.assertIn("1 to change, 1 already private, 1 missing", text)
        self.assertEqual(fake.renames, [])


class SecureMediaClearsCachedTypeTests(TestCase):
    def test_apply_drops_the_cached_public_type(self):
        from apps.core.cloudinary_storage import delivery_cache_key, stored_delivery_type

        cache.clear()
        muni, dept, users, report, rec = make_world()
        Evidence.objects.create(recommendation=rec, file=LEGACY, uploaded_by=users["emp"])
        fake = FakeCloudinary({LEGACY: "upload"})
        with mock.patch("apps.core.media_views.cloudinary_ready", return_value=True), mock.patch(
            "apps.core.management.commands.secure_media.configure_cloudinary"
        ), mock.patch("cloudinary.api.resource", side_effect=fake.resource), mock.patch(
            "cloudinary.uploader.rename", side_effect=fake.rename
        ):
            self.assertEqual(stored_delivery_type(LEGACY, "raw"), "upload")
            call_command("secure_media", "--apply", stdout=StringIO(), stderr=StringIO())
            self.assertIsNone(cache.get(delivery_cache_key(LEGACY, "raw")))
            self.assertEqual(stored_delivery_type(LEGACY, "raw"), "private")
            from apps.core.models import MediaAsset

            self.assertEqual(MediaAsset.objects.get(public_id=LEGACY).delivery_type, "private")
