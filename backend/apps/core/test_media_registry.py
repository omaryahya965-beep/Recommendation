"""Review findings 2, 3, 4 (G2): the delivery type of each Cloudinary file.

* The type is stored per file (`MediaAsset`): recorded at upload and by
  `secure_media`, looked up in the Admin API at most once for a legacy file,
  never on every open, and never dependent on the cache being shared.
* A Cloudinary "not found" is recognised by its exception class; a rate limit
  or a network error is a translated "temporarily unavailable" (503), never a
  link signed for a guessed type.
* `delete()` destroys the file with its real type and logs when nothing was
  found.
* `secure_media --apply` writes a manifest (`MediaConversion`); `--revert`
  restores only those files, never a file that was private from the start.

Cloudinary is mocked; nothing here reaches it.
"""
import json
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from cloudinary.exceptions import GeneralError, NotFound, RateLimited
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from apps.core.cloudinary_storage import CloudinaryMediaStorage
from apps.core.models import MediaAsset, MediaConversion
from apps.core.test_secure_media import FakeCloudinary
from apps.core.testing import make_world
from apps.workflow.models import Evidence

LEGACY = "evidence/2026/10/legacy-proof.pdf"
PRIVATE = "evidence/2026/10/private-proof.pdf"
BORN_PRIVATE = "evidence/2026/10/born-private.pdf"
GONE = "evidence/2026/10/gone-proof.pdf"


class CountingFake(FakeCloudinary):
    def __init__(self, assets):
        super().__init__(assets)
        self.lookups = 0
        self.destroyed = []

    def resource(self, *args, **kwargs):
        self.lookups += 1
        return super().resource(*args, **kwargs)

    def destroy(self, public_id, resource_type="image", type="upload", **kwargs):
        if self.assets.get(public_id) != type:
            return {"result": "not found"}
        del self.assets[public_id]
        self.destroyed.append((public_id, type))
        return {"result": "ok"}


class Cloud(TestCase):
    def setUp(self):
        import cloudinary

        cache.clear()
        cloudinary.config(cloud_name="demo", api_key="123", api_secret="abc", secure=True)

    def patches(self, fake, **extra):
        stack = [
            mock.patch("apps.core.cloudinary_storage.configure_cloudinary"),
            mock.patch("cloudinary.api.resource", side_effect=extra.get("resource", fake.resource)),
            mock.patch("cloudinary.uploader.destroy", side_effect=fake.destroy),
            mock.patch("cloudinary.uploader.rename", side_effect=extra.get("rename", fake.rename)),
        ]
        return stack

    def serve(self, fake, name, **extra):
        from apps.core.media_views import serve_protected_file

        patches = self.patches(fake, **extra)
        for p in patches:
            p.start()
        try:
            field_file = SimpleNamespace(storage=CloudinaryMediaStorage(), name=name)
            return serve_protected_file(field_file, SimpleNamespace(query_params={"link": "1"}))
        finally:
            for p in patches:
                p.stop()


class DeliveryTypeRegistryTests(Cloud):
    def test_a_legacy_file_is_looked_up_once_not_on_every_open(self):
        fake = CountingFake({LEGACY: "upload"})
        self.assertEqual(self.serve(fake, LEGACY).status_code, 200)
        first = fake.lookups
        self.assertGreaterEqual(first, 1)
        # A per-process or cleared cache must not bring the lookups back.
        cache.clear()
        for _ in range(3):
            response = self.serve(fake, LEGACY)
            self.assertIn("type=upload", json.loads(response.content)["url"])
        self.assertEqual(fake.lookups, first)
        self.assertEqual(MediaAsset.objects.get(public_id=LEGACY).delivery_type, "upload")

    def test_an_upload_records_its_type_so_opening_needs_no_lookup(self):
        fake = CountingFake({})

        def upload(content, **options):
            public_id = f"{options['folder']}/{options['filename_override']}"
            fake.assets[public_id] = options["type"]
            return {"public_id": public_id, "type": options["type"]}

        with mock.patch("apps.core.cloudinary_storage.configure_cloudinary"), mock.patch(
            "cloudinary.uploader.upload", side_effect=upload
        ):
            from django.core.files.base import ContentFile

            name = CloudinaryMediaStorage().save("evidence/2026/11/new.pdf", ContentFile(b"%PDF-1.4"))
        response = self.serve(fake, name)
        self.assertEqual(response.status_code, 200)
        self.assertIn("type=private", json.loads(response.content)["url"])
        self.assertEqual(fake.lookups, 0)

    def test_not_found_is_recognised_by_class_not_by_message(self):
        def resource(public_id, resource_type="image", type="upload", **kwargs):
            raise NotFound("gone")  # no "not found" text

        response = self.serve(CountingFake({}), GONE, resource=resource)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(json.loads(response.content)["code"], "file_unavailable")

    def test_rate_limit_is_temporarily_unavailable_not_a_broken_link(self):
        def resource(*args, **kwargs):
            raise RateLimited("Rate Limit Exceeded")

        response = self.serve(CountingFake({LEGACY: "upload"}), LEGACY, resource=resource)
        self.assertEqual(response.status_code, 503)
        body = json.loads(response.content)
        self.assertEqual(body["code"], "file_temporarily_unavailable")
        self.assertNotIn("url", body)
        self.assertFalse(MediaAsset.objects.filter(public_id=LEGACY).exists())

    def test_network_error_is_temporarily_unavailable(self):
        def resource(*args, **kwargs):
            raise GeneralError("connection reset")

        response = self.serve(CountingFake({LEGACY: "upload"}), LEGACY, resource=resource)
        self.assertEqual(response.status_code, 503)


class DeleteTests(Cloud):
    def delete(self, fake, name):
        patches = self.patches(fake)
        for p in patches:
            p.start()
        try:
            with self.assertLogs("apps.core", level="WARNING") as logs:
                CloudinaryMediaStorage().delete(name)
                import logging

                logging.getLogger("apps.core").warning("marker")
            return logs.output
        finally:
            for p in patches:
                p.stop()

    def test_a_legacy_public_file_is_deleted_with_its_real_type(self):
        fake = CountingFake({LEGACY: "upload"})
        self.delete(fake, LEGACY)
        self.assertEqual(fake.destroyed, [(LEGACY, "upload")])
        self.assertNotIn(LEGACY, fake.assets)
        self.assertFalse(MediaAsset.objects.filter(public_id=LEGACY).exists())

    def test_nothing_found_is_logged(self):
        logs = self.delete(CountingFake({}), GONE)
        self.assertTrue(any("cloudinary_delete_not_found" in line and GONE in line for line in logs), logs)


class SecureMediaManifestTests(Cloud):
    def setUp(self):
        super().setUp()
        self.muni, self.dept, self.users, self.report, self.rec = make_world()
        for name in (LEGACY, PRIVATE, BORN_PRIVATE, GONE):
            Evidence.objects.create(recommendation=self.rec, file=name, uploaded_by=self.users["emp"])

    def run_command(self, fake, *args, **extra):
        out = StringIO()
        with mock.patch("apps.core.media_views.cloudinary_ready", return_value=True), mock.patch(
            "apps.core.management.commands.secure_media.configure_cloudinary"
        ), mock.patch("cloudinary.api.resource", side_effect=extra.get("resource", fake.resource)), mock.patch(
            "cloudinary.uploader.rename", side_effect=extra.get("rename", fake.rename)
        ):
            call_command("secure_media", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_dry_run_lists_type_per_file_and_changes_nothing(self):
        fake = CountingFake({LEGACY: "upload", PRIVATE: "private", BORN_PRIVATE: "private"})
        out = self.run_command(fake, "--dry-run")
        self.assertIn(f"exists  public (upload)  raw:{LEGACY}", out)
        self.assertIn(f"exists  private  raw:{PRIVATE}", out)
        self.assertIn(f"MISSING  raw:{GONE}", out)
        self.assertEqual(fake.renames, [])
        self.assertFalse(MediaConversion.objects.exists())

    def test_apply_writes_a_manifest_and_revert_restores_only_those_files(self):
        fake = CountingFake({LEGACY: "upload", PRIVATE: "private", BORN_PRIVATE: "private"})
        out = self.run_command(fake, "--apply")
        self.assertIn("changed=1", out)
        row = MediaConversion.objects.get()
        self.assertEqual((row.public_id, row.from_type, row.to_type), (LEGACY, "upload", "private"))
        self.assertIsNone(row.reverted_at)
        self.assertEqual(MediaAsset.objects.get(public_id=LEGACY).delivery_type, "private")

        # Idempotent.
        self.run_command(fake, "--apply")
        self.assertEqual(MediaConversion.objects.count(), 1)
        self.assertEqual(len(fake.renames), 1)

        out = self.run_command(fake, "--revert", "--dry-run")
        self.assertIn(f"would make public raw:{LEGACY}", out)
        self.assertNotIn(BORN_PRIVATE, [line for line in out.splitlines() if line.startswith("would")][0])

        self.run_command(fake, "--revert", "--apply")
        self.assertEqual(fake.assets, {LEGACY: "upload", PRIVATE: "private", BORN_PRIVATE: "private"})
        self.assertIsNotNone(MediaConversion.objects.get().reverted_at)
        self.assertEqual(MediaAsset.objects.get(public_id=LEGACY).delivery_type, "upload")
        # Idempotent: a second revert changes nothing.
        renames = len(fake.renames)
        self.run_command(fake, "--revert", "--apply")
        self.assertEqual(len(fake.renames), renames)

    def test_concurrent_rename_counts_as_already_changed(self):
        fake = CountingFake({LEGACY: "upload"})

        def rename(from_id, to_id, resource_type="image", type="upload", to_type=None, **kwargs):
            fake.assets[from_id] = to_type  # another run got there first
            raise NotFound(f"{from_id}")

        out = self.run_command(fake, "--apply", rename=rename)
        self.assertIn("changed=0 already=", out)
        self.assertIn("failed=0", out)
        self.assertEqual(MediaAsset.objects.get(public_id=LEGACY).delivery_type, "private")

    def test_rate_limit_during_apply_is_reported_and_writes_no_manifest(self):
        fake = CountingFake({LEGACY: "upload"})

        def rename(*args, **kwargs):
            raise RateLimited("Rate Limit Exceeded")

        out = self.run_command(fake, "--apply", rename=rename)
        self.assertIn("failed=1", out)
        self.assertFalse(MediaConversion.objects.exists())
        self.assertEqual(fake.assets[LEGACY], "upload")
