"""Production media backend using the official Cloudinary Python SDK.

django-cloudinary-storage is unmaintained on PyPI (0.3.0, 2020) and still
documents DEFAULT_FILE_STORAGE. The official ``cloudinary`` package supports
Django 5.x and is what Cloudinary currently documents.

This storage is wired only from production STORAGES. Dev keeps FileSystemStorage.
"""
from __future__ import annotations

import os
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


def configure_cloudinary(
    *,
    cloudinary_url: str = "",
    cloud_name: str = "",
    api_key: str = "",
    api_secret: str = "",
) -> None:
    """Apply credentials. Prefer CLOUDINARY_URL; otherwise the three-part form.

    ``cloudinary.config(cloudinary_url=...)`` does not parse the URL. The SDK
    reads ``CLOUDINARY_URL`` from the environment when Config is constructed,
    so we set that env var and reset, or pass the three fields explicitly.
    """
    import cloudinary

    url = (cloudinary_url or "").strip()
    name = (cloud_name or "").strip()
    key = (api_key or "").strip()
    secret = (api_secret or "").strip()

    if url:
        if os.environ.get("CLOUDINARY_URL") != url:
            os.environ["CLOUDINARY_URL"] = url
            cloudinary.reset_config()
        cloudinary.config(secure=True)
        return
    if name and key and secret:
        cloudinary.config(
            cloud_name=name,
            api_key=key,
            api_secret=secret,
            secure=True,
        )
        return
    if os.environ.get("CLOUDINARY_URL") or os.environ.get("CLOUDINARY_CLOUD_NAME"):
        cloudinary.config(secure=True)


def delivery_type() -> str:
    from django.conf import settings

    return getattr(settings, "CLOUDINARY_DELIVERY_TYPE", "private") or "private"


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}

# A file reported missing is re-checked after this many seconds. Performance
# only: a per-process cache just means another lookup, never a wrong answer.
MISSING_CACHE_SECONDS = 60
KNOWN_TYPES = ("upload", "private", "authenticated")


class AssetMissing(Exception):
    """The referenced file is not in Cloudinary under any delivery type."""


class AssetTemporarilyUnavailable(Exception):
    """Cloudinary could not be asked right now (rate limit, network)."""


def missing_cache_key(public_id: str, resource_type: str) -> str:
    return f"cloudinary:missing:{resource_type}:{public_id}"


# Kept for callers of round 3 (secure_media clears it).
delivery_cache_key = missing_cache_key


def is_not_found(exc) -> bool:
    """Cloudinary's "not found", by exception class (G2), never by text."""
    from cloudinary.exceptions import NotFound

    return isinstance(exc, NotFound)


def record_delivery_type(public_id: str, resource_type: str, kind: str) -> None:
    from django.core.cache import cache

    from apps.core.models import MediaAsset

    MediaAsset.objects.update_or_create(
        public_id=public_id, resource_type=resource_type, defaults={"delivery_type": kind}
    )
    cache.delete(missing_cache_key(public_id, resource_type))


def forget_delivery_type(public_id: str, resource_type: str) -> None:
    from apps.core.models import MediaAsset

    MediaAsset.objects.filter(public_id=public_id, resource_type=resource_type).delete()


def lookup_delivery_type(public_id: str, resource_type: str):
    """Ask the Cloudinary Admin API which type the asset has; None if missing.

    The configured type is tried first. Raises AssetTemporarilyUnavailable on
    anything other than "not found" (rate limit, network)."""
    import cloudinary.api

    configured = delivery_type()
    for kind in [configured] + [kind for kind in KNOWN_TYPES if kind != configured]:
        try:
            cloudinary.api.resource(public_id, resource_type=resource_type, type=kind)
        except Exception as exc:
            if is_not_found(exc):
                continue
            import logging

            logging.getLogger("apps.core").warning(
                "cloudinary_lookup_failed public_id=%s error=%s", public_id, type(exc).__name__
            )
            raise AssetTemporarilyUnavailable(public_id) from exc
        return kind
    return None


def stored_delivery_type(public_id: str, resource_type: str):
    """The delivery type the asset is really stored with, or None if missing.

    D22 / G2: read from `MediaAsset` (recorded at upload and by
    `secure_media`). A file without a row is a legacy upload: it is looked up
    once and recorded. Raises AssetTemporarilyUnavailable when Cloudinary
    cannot be asked.
    """
    from django.core.cache import cache

    from apps.core.models import MediaAsset

    known = (
        MediaAsset.objects.filter(public_id=public_id, resource_type=resource_type)
        .values_list("delivery_type", flat=True)
        .first()
    )
    if known:
        return known
    if cache.get(missing_cache_key(public_id, resource_type)):
        return None
    kind = lookup_delivery_type(public_id, resource_type)
    if kind is None:
        cache.set(missing_cache_key(public_id, resource_type), True, MISSING_CACHE_SECONDS)
        return None
    record_delivery_type(public_id, resource_type, kind)
    return kind


def resource_type_for_name(name: str) -> str:
    """Cloudinary resource_type for a stored filename.

    PDFs, Office docs, zip, and txt must be ``raw``. Uploading them as
    ``image`` makes Cloudinary try to decode them as pictures.
    """
    ext = Path(name.replace("\\", "/")).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return "raw"


@deconstructible
class CloudinaryMediaStorage(Storage):
    """Default production FileField backend. Resource type is per filename."""

    def __init__(self, **_options):
        super().__init__()

    def _save(self, name, content):
        import cloudinary.uploader

        configure_cloudinary()
        name = name.replace("\\", "/")
        resource_type = resource_type_for_name(name)
        folder, filename = os.path.split(name)
        if hasattr(content, "seek"):
            content.seek(0)
        options = {
            "resource_type": resource_type,
            "type": delivery_type(),
            "use_filename": True,
            "unique_filename": True,
            "overwrite": False,
            "filename_override": filename or name,
        }
        if folder:
            options["folder"] = folder
        try:
            result = cloudinary.uploader.upload(content, timeout=40, **options)
        except Exception as exc:
            from apps.core.exceptions import StorageUnavailable

            raise StorageUnavailable(
                "Could not store the uploaded file. Try again with a smaller PDF or image."
            ) from exc
        stored = self._stored_name(
            result, fallback_name=name, resource_type=resource_type
        )
        # G2: the type is known now; opening the file never needs a lookup.
        record_delivery_type(
            self._cloudinary_public_id(stored), resource_type, result.get("type") or options["type"]
        )
        return stored

    def _stored_name(
        self, result: dict, *, fallback_name: str, resource_type: str
    ) -> str:
        public_id = result.get("public_id") or fallback_name
        # Raw public_ids keep the original extension; do not append format again.
        if resource_type == "raw":
            return public_id
        fmt = (result.get("format") or Path(fallback_name).suffix.lstrip(".")).lower()
        if fmt and not public_id.lower().endswith(f".{fmt}"):
            return f"{public_id}.{fmt}"
        return public_id

    def _cloudinary_public_id(self, name: str) -> str:
        name = name.replace("\\", "/")
        if resource_type_for_name(name) == "raw":
            return name
        suffix = Path(name).suffix
        if suffix:
            return name[: -len(suffix)]
        return name

    def url(self, name, attachment=False):
        """A signed download link that expires (CLOUDINARY_SIGNED_URL_SECONDS).

        Never the plain CDN URL: evidence is confidential, and a leaked link
        must stop working. Only the authorization-checked API endpoints
        call this.
        """
        import time

        import cloudinary.utils
        from django.conf import settings

        configure_cloudinary()
        name = name.replace("\\", "/")
        resource_type = resource_type_for_name(name)
        fmt = "" if resource_type == "raw" else Path(name).suffix.lstrip(".").lower()
        public_id = self._cloudinary_public_id(name)
        # D22: sign for the type the asset really has (legacy files are
        # public until `secure_media --apply`); still a signed, expiring API
        # link, never the permanent CDN URL.
        kind = stored_delivery_type(public_id, resource_type)
        if kind is None:
            raise AssetMissing(name)
        return cloudinary.utils.private_download_url(
            public_id,
            fmt,
            resource_type=resource_type,
            type=kind,
            expires_at=int(time.time()) + int(getattr(settings, "CLOUDINARY_SIGNED_URL_SECONDS", 300)),
            attachment=attachment,
        )

    def exists(self, name):
        # Collision handling is Cloudinary unique_filename. Do not HEAD the CDN.
        return False

    def delete(self, name):
        """Destroy the asset with its REAL delivery type (G2): a legacy public
        file deleted as "private" would stay on the CDN at its permanent
        URL. The recorded type is tried first, then every other type (a
        destroy that finds nothing is cheap and needs no Admin API lookup).
        Nothing found is logged."""
        import logging

        import cloudinary.uploader

        log = logging.getLogger("apps.core")
        configure_cloudinary()
        resource_type = resource_type_for_name(name)
        public_id = self._cloudinary_public_id(name)
        from apps.core.models import MediaAsset

        kind = (
            MediaAsset.objects.filter(public_id=public_id, resource_type=resource_type)
            .values_list("delivery_type", flat=True)
            .first()
        )
        kinds = [kind] if kind else [delivery_type()]
        kinds += [other for other in KNOWN_TYPES if other not in kinds]
        for other in kinds:
            result = cloudinary.uploader.destroy(
                public_id, resource_type=resource_type, type=other, invalidate=True
            )
            if (result or {}).get("result") == "ok":
                forget_delivery_type(public_id, resource_type)
                return
        forget_delivery_type(public_id, resource_type)
        log.warning("cloudinary_delete_not_found public_id=%s resource_type=%s", public_id, resource_type)

    def _open(self, name, mode="rb"):
        from urllib.request import urlopen

        with urlopen(self.url(name), timeout=20) as response:
            return ContentFile(response.read(), name=name)

    def get_accessed_time(self, name):
        raise NotImplementedError("Cloudinary does not expose access time.")

    def get_created_time(self, name):
        raise NotImplementedError("Cloudinary does not expose created time.")

    def get_modified_time(self, name):
        raise NotImplementedError("Cloudinary does not expose modified time.")
