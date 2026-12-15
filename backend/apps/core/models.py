from django.conf import settings
from django.db import models


class AuditTrail(models.Model):
    """Append-only action log.

    The system itself is an audit tool, so entries can never be updated or
    deleted once written. This is enforced at the model level; the API layer
    exposes read-only access only.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="trail_entries"
    )
    action = models.CharField(max_length=255)
    recommendation = models.ForeignKey(
        "audits.Recommendation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="trail_entries",
    )
    report = models.ForeignKey(
        "audits.AuditReport",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="trail_entries",
    )
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["recommendation", "created_at"])]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("AuditTrail entries are append-only and cannot be updated.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("AuditTrail entries are append-only and cannot be deleted.")

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.user} {self.action}"


def log_action(user, action, recommendation=None, report=None, **metadata):
    """Convenience helper used by every workflow mutation."""
    return AuditTrail.objects.create(
        user=user,
        action=action,
        recommendation=recommendation,
        report=report,
        metadata=metadata,
    )


class MediaAsset(models.Model):
    """The Cloudinary delivery type each stored file really has (review G2).

    Files uploaded before S6 are public (`upload`), later ones private. The
    authorised download signs a link for this type. It is recorded at upload
    and by `secure_media`; a file with no row (a legacy upload) is looked up
    in the Cloudinary Admin API once and recorded, so opening a file never
    calls the rate-limited Admin API again, and correctness never depends on
    the cache being shared between instances.
    """

    public_id = models.CharField(max_length=500)
    resource_type = models.CharField(max_length=20)
    delivery_type = models.CharField(max_length=20)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["resource_type", "public_id"], name="core_mediaasset_unique_id")
        ]

    def __str__(self):
        return f"{self.resource_type}:{self.public_id} ({self.delivery_type})"


class MediaConversion(models.Model):
    """Manifest of `secure_media --apply`: exactly the files it changed, so
    `--revert` restores those and never makes a born-private file public."""

    public_id = models.CharField(max_length=500)
    resource_type = models.CharField(max_length=20)
    from_type = models.CharField(max_length=20)
    to_type = models.CharField(max_length=20)
    changed_at = models.DateTimeField(auto_now_add=True)
    reverted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["changed_at", "id"]

    def __str__(self):
        return f"{self.resource_type}:{self.public_id} {self.from_type}->{self.to_type}"
