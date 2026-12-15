"""Signed Cloudinary upload params so browsers can send files past Vercel’s body limit."""
from __future__ import annotations

import os
import time

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.cloudinary_storage import configure_cloudinary, delivery_type, resource_type_for_name
from apps.core.uploads import allowed_formats_param, signed_upload_tags
from config.settings.storage import cloudinary_enabled

PURPOSES = {
    "evidence": "evidence/%Y/%m",
    "response": "responses",
}


def cloudinary_ready() -> bool:
    return cloudinary_enabled(
        cloudinary_url=getattr(settings, "CLOUDINARY_URL", "") or os.environ.get("CLOUDINARY_URL", ""),
        cloud_name=getattr(settings, "CLOUDINARY_CLOUD_NAME", "") or os.environ.get("CLOUDINARY_CLOUD_NAME", ""),
        api_key=getattr(settings, "CLOUDINARY_API_KEY", "") or os.environ.get("CLOUDINARY_API_KEY", ""),
        api_secret=getattr(settings, "CLOUDINARY_API_SECRET", "") or os.environ.get("CLOUDINARY_API_SECRET", ""),
    )


def max_upload_bytes(*, direct_upload: bool) -> int:
    """Respect MAX_UPLOAD_SIZE_MB (default 20). Cap only on Vercel without Cloudinary."""
    max_mb = int(getattr(settings, "MAX_UPLOAD_SIZE_MB", 20) or 20)
    limit = max_mb * 1024 * 1024
    # Vercel Functions reject bodies above ~4.5MB unless the browser uploads to Cloudinary.
    if os.environ.get("VERCEL") and not direct_upload:
        limit = min(limit, 4 * 1024 * 1024)
    return limit


def build_signed_upload_params(
    folder: str, timestamp: int, *, tags: str = "", allowed_formats: str = ""
) -> dict[str, str]:
    """Fields the browser must POST to Cloudinary, as strings.

    ``cloudinary.utils.api_sign_request`` skips falsy values, so a Python
    ``overwrite=False`` is omitted from the hash while the form still sends
    ``overwrite=false``. Cloudinary then reports Invalid Signature. String
    ``"true"`` / ``"false"`` stay in both the hash and the POST body.

    ``tags`` and ``allowed_formats`` are signed too, so the browser cannot
    strip the ownership stamp or widen the accepted file types: changing
    either one invalidates the signature. ``tags`` is what
    ``apps.core.uploads.claim_uploaded_file`` later checks against the caller.
    """
    params = {
        "folder": folder,
        "overwrite": "false",
        # Signed: the browser cannot store a confidential file as public.
        "type": delivery_type(),
        "timestamp": str(timestamp),
        "unique_filename": "true",
        "use_filename": "true",
    }
    if tags:
        params["tags"] = tags
    if allowed_formats:
        params["allowed_formats"] = allowed_formats
    return params


def sign_upload_params(params: dict[str, str], api_secret: str) -> str:
    import cloudinary.utils

    try:
        return cloudinary.utils.api_sign_request(params, api_secret, signature_version=1)
    except TypeError:
        return cloudinary.utils.api_sign_request(params, api_secret)


def serve_protected_file(field_file, request=None):
    """The file itself, for a caller the view has already authorized.

    Local storage streams the bytes (there is no public media route), with
    nosniff and a sandbox policy so an uploaded file can never run as a page.
    Cloudinary hands out a signed download link that expires in minutes:
    streaming through a serverless function would hit its response size
    limit, and a private asset has no public URL to leak. With `?link=1` the
    link comes back as JSON so the browser can navigate to it (a fetch that
    followed a redirect to api.cloudinary.com would need CORS there; round 2,
    2.6); without it, a redirect as before.
    """
    import os

    from django.http import FileResponse, JsonResponse
    from django.shortcuts import redirect

    from apps.core.cloudinary_storage import CloudinaryMediaStorage

    from apps.core.cloudinary_storage import AssetMissing, AssetTemporarilyUnavailable

    # D22: a file that is gone is a translated error in the app, never a
    # link to Cloudinary's raw JSON page and never a 500.
    unavailable = JsonResponse(
        {"detail": "The file is not available.", "code": "file_unavailable", "params": {"name": os.path.basename(field_file.name)}},
        status=404,
    )
    name = os.path.basename(field_file.name)
    if isinstance(field_file.storage, CloudinaryMediaStorage):
        params = request.query_params if request is not None else {}
        attachment = params.get("download") == "1"
        try:
            url = field_file.storage.url(field_file.name, attachment=attachment)
        except AssetMissing:
            return unavailable
        except AssetTemporarilyUnavailable:
            # G2: never a link signed for a guessed type.
            return JsonResponse(
                {"detail": "The file storage is temporarily unavailable. Try again in a minute.",
                 "code": "file_temporarily_unavailable", "params": {"name": name}},
                status=503,
            )
        if params.get("link") == "1":
            return JsonResponse({"url": url, "name": name, "storage": "signed_link"})
        return redirect(url)
    try:
        handle = field_file.open("rb")
    except (FileNotFoundError, OSError):
        return unavailable
    response = FileResponse(handle, filename=name)
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox"
    return response


class EvidenceDownloadView(APIView):
    """Authorization-checked access to an evidence file.

    Evidence is confidential audit material, so downloads go through the API:
    the caller must be able to see the parent recommendation under the normal
    row scoping, and every access is written to the audit trail. The storage
    URL is never handed to a client that failed this check.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from apps.audits.models import Recommendation
        from apps.core.models import log_action
        from apps.core.permissions import scope_recommendations
        from apps.workflow.models import Evidence

        visible = scope_recommendations(
            Recommendation.objects.all(), request.user
        ).values_list("id", flat=True)
        evidence = (
            Evidence.objects.select_related("recommendation__report")
            .filter(pk=pk, recommendation_id__in=visible)
            .first()
        )
        if evidence is None or not evidence.file:
            return Response({"detail": "Evidence not found."}, status=404)

        log_action(
            request.user,
            "evidence_downloaded",
            recommendation=evidence.recommendation,
            report=evidence.recommendation.report,
            evidence_id=evidence.id,
            file_name=evidence.file.name,
        )
        return serve_protected_file(evidence.file, request)


class MediaSignView(APIView):
    """Return signed Cloudinary params, or {direct_upload: false} for local disk."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not cloudinary_ready():
            return Response({"direct_upload": False, "max_bytes": max_upload_bytes(direct_upload=False)})

        purpose = (request.data.get("purpose") or "evidence").strip()
        if purpose not in PURPOSES:
            return Response({"detail": "Invalid upload purpose."}, status=400)

        filename = (request.data.get("filename") or "file").strip() or "file"
        folder_tpl = PURPOSES[purpose]
        folder = timezone.now().strftime(folder_tpl) if "%Y" in folder_tpl else folder_tpl
        timestamp = int(time.time())
        params = build_signed_upload_params(
            folder,
            timestamp,
            tags=signed_upload_tags(request.user),
            allowed_formats=allowed_formats_param(),
        )

        configure_cloudinary(
            cloudinary_url=getattr(settings, "CLOUDINARY_URL", "") or os.environ.get("CLOUDINARY_URL", ""),
            cloud_name=getattr(settings, "CLOUDINARY_CLOUD_NAME", "") or os.environ.get("CLOUDINARY_CLOUD_NAME", ""),
            api_key=getattr(settings, "CLOUDINARY_API_KEY", "") or os.environ.get("CLOUDINARY_API_KEY", ""),
            api_secret=getattr(settings, "CLOUDINARY_API_SECRET", "") or os.environ.get("CLOUDINARY_API_SECRET", ""),
        )
        import cloudinary

        cfg = cloudinary.config()
        if not cfg.api_secret or not cfg.api_key or not cfg.cloud_name:
            return Response({"direct_upload": False, "max_bytes": max_upload_bytes(direct_upload=False)})

        signature = sign_upload_params(params, cfg.api_secret)
        return Response(
            {
                "direct_upload": True,
                "cloud_name": cfg.cloud_name,
                "api_key": cfg.api_key,
                "timestamp": timestamp,
                "signature": signature,
                "folder": folder,
                "resource_type": resource_type_for_name(filename),
                "max_bytes": max_upload_bytes(direct_upload=True),
                "fields": params,
            }
        )
