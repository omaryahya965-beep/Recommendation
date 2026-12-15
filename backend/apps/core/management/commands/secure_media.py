"""Make existing Cloudinary uploads private (S6), safely and repeatably.

Files uploaded before CLOUDINARY_DELIVERY_TYPE=private were stored with the
public "upload" type: their plain CDN URL serves the file to anyone. This
command converts every evidence file and response attachment the database
references to the configured private type. The database keeps the same names.

It asks Cloudinary for each asset's current type first, so it is idempotent:
an asset that is already private is left alone, and a second run changes
nothing. Without --apply it only lists what it would change, and reports
every referenced file: whether the asset exists and its delivery type, with
MISSING for a file the database references but Cloudinary does not have
(QA round 3, D22).

Review G2: every file the command converts is written to a manifest
(`core.MediaConversion`), and the type of every file it sees is recorded
(`core.MediaAsset`), so downloads sign for the right type without asking the
Admin API. `--revert` restores ONLY the files in the manifest: a file that
was private from the start is never made public.

    python manage.py secure_media                 # dry run (same as --dry-run)
    python manage.py secure_media --apply         # convert public -> private
    python manage.py secure_media --revert        # dry run of the rollback
    python manage.py secure_media --revert --apply   # manifest files back to public

Rollback: `--revert --apply`, then set CLOUDINARY_DELIVERY_TYPE=upload and
redeploy, so new uploads are public too. See DEPLOY.md.
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core.cloudinary_storage import (
    CloudinaryMediaStorage,
    configure_cloudinary,
    delivery_type,
    is_not_found,
    record_delivery_type,
    resource_type_for_name,
)

PUBLIC = "upload"


def referenced_names():
    from apps.workflow.models import Evidence, ManagementResponse

    seen = set()
    for model, field in ((Evidence, "file"), (ManagementResponse, "attachment")):
        for name in model.objects.exclude(**{field: ""}).values_list(field, flat=True).order_by(field):
            if name and name not in seen:
                seen.add(name)
                yield name


class Command(BaseCommand):
    help = "Convert existing public Cloudinary uploads to the private delivery type (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Make the changes (default: dry run).")
        parser.add_argument("--dry-run", action="store_true", help="Only list what would change (the default).")
        parser.add_argument("--revert", action="store_true", help="Roll back the files a previous --apply changed.")

    def handle(self, *args, apply=False, dry_run=False, revert=False, **options):
        from apps.core.media_views import cloudinary_ready

        if apply and dry_run:
            raise CommandError("Use either --apply or --dry-run, not both.")
        if not cloudinary_ready():
            raise CommandError("Cloudinary is not configured; local files are already served only through the API.")

        configure_cloudinary()
        private = delivery_type()
        if private == PUBLIC:
            raise CommandError('CLOUDINARY_DELIVERY_TYPE is "upload" (public); set it to "private" first.')
        if revert:
            return self._revert(apply)
        return self._secure(private, apply)

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _stored_as(public_id, resource_type, kind):
        import cloudinary.api

        try:
            cloudinary.api.resource(public_id, resource_type=resource_type, type=kind)
            return True
        except Exception as exc:
            if is_not_found(exc):
                return False
            raise

    @staticmethod
    def _rename(public_id, resource_type, source, target):
        import cloudinary.uploader

        cloudinary.uploader.rename(
            public_id, public_id, resource_type=resource_type,
            type=source, to_type=target, invalidate=True,
        )

    # -- public -> private -----------------------------------------------------
    def _secure(self, private, apply):
        from apps.core.models import MediaConversion

        label = {PUBLIC: "public (upload)"}
        storage = CloudinaryMediaStorage()
        changed = already = missing = failed = 0
        pending = []
        for name in referenced_names():
            public_id = storage._cloudinary_public_id(name)
            resource_type = resource_type_for_name(name)
            try:
                if self._stored_as(public_id, resource_type, PUBLIC):
                    pending.append((public_id, resource_type))
                    self.stdout.write(f"exists  {label[PUBLIC]}  {resource_type}:{public_id}")
                elif self._stored_as(public_id, resource_type, private):
                    already += 1
                    self.stdout.write(f"exists  {private}  {resource_type}:{public_id}")
                    if apply:
                        record_delivery_type(public_id, resource_type, private)
                else:
                    missing += 1
                    self.stdout.write(f"MISSING  {resource_type}:{public_id}  (referenced by the database, not in Cloudinary)")
            except Exception as exc:
                failed += 1
                self.stderr.write(f"could not read {public_id}: {type(exc).__name__}: {exc}")

        if not apply:
            for public_id, resource_type in pending:
                self.stdout.write(f"would make private {resource_type}:{public_id} ({PUBLIC} -> {private})")
            self.stdout.write(
                f"{len(pending)} to change, {already} already private, {missing} missing"
                + (f", {failed} unreadable" if failed else "")
                + ". Nothing was changed (dry run)."
            )
            return

        for public_id, resource_type in pending:
            try:
                self._rename(public_id, resource_type, PUBLIC, private)
            except Exception as exc:
                if is_not_found(exc) and self._concurrently_done(public_id, resource_type, private):
                    already += 1  # changed by a concurrent run
                    record_delivery_type(public_id, resource_type, private)
                else:
                    failed += 1
                    self.stderr.write(f"failed {public_id}: {type(exc).__name__}: {exc}")
                continue
            MediaConversion.objects.create(
                public_id=public_id, resource_type=resource_type, from_type=PUBLIC, to_type=private
            )
            # Downloads sign for the new type from now on (D22 / G2).
            record_delivery_type(public_id, resource_type, private)
            changed += 1
        style = self.style.SUCCESS if not failed else self.style.WARNING
        self.stdout.write(style(f"changed={changed} already={already} missing={missing} failed={failed}"))

    def _concurrently_done(self, public_id, resource_type, target):
        try:
            return self._stored_as(public_id, resource_type, target)
        except Exception:
            return False

    # -- rollback: only the manifest ----------------------------------------
    def _revert(self, apply):
        from apps.core.models import MediaConversion

        rows = list(MediaConversion.objects.filter(reverted_at__isnull=True))
        restored = already = failed = 0
        if not rows:
            self.stdout.write("The manifest is empty: no file was made private by --apply. Nothing to revert.")
        for row in rows:
            ref = f"{row.resource_type}:{row.public_id}"
            if not apply:
                self.stdout.write(f"would make public {ref} ({row.to_type} -> {row.from_type})")
                continue
            try:
                self._rename(row.public_id, row.resource_type, row.to_type, row.from_type)
                restored += 1
            except Exception as exc:
                if is_not_found(exc) and self._concurrently_done(row.public_id, row.resource_type, row.from_type):
                    already += 1
                else:
                    failed += 1
                    self.stderr.write(f"failed {row.public_id}: {type(exc).__name__}: {exc}")
                    continue
            record_delivery_type(row.public_id, row.resource_type, row.from_type)
            row.reverted_at = timezone.now()
            row.save(update_fields=["reverted_at"])
        if not apply:
            self.stdout.write(f"{len(rows)} to restore from the manifest. Nothing was changed (dry run).")
            return
        style = self.style.SUCCESS if not failed else self.style.WARNING
        self.stdout.write(style(f"restored={restored} already={already} failed={failed}"))
