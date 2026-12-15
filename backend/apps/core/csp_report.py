"""Collector for Content-Security-Policy violation reports (review G5).

The frontend sends its CSP as Report-Only (frontend/lib/securityHeaders.ts).
Browsers POST each violation here, in either format:

* `report-uri`: one `{"csp-report": {...}}` object (application/csp-report);
* `report-to` (Reporting API): a list of `{"type": "csp-violation", "body":
  {...}}` (application/reports+json).

No authentication (browsers send no credentials with reports), throttled per
client IP, at most 64 KB and 20 reports per request. Only the directive, the
origin/path of the URLs (never a query string or fragment, which can hold
tokens or search terms) and the source line are logged, at WARNING on the
`apps.core.csp` logger. Reading them: docs/security-csp.md.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import BaseParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

logger = logging.getLogger("apps.core.csp")

MAX_BODY = 64 * 1024
MAX_REPORTS = 20


class TooLarge(ParseError):
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    default_code = "payload_too_large"


class ReportParser(BaseParser):
    """Any body: reports arrive as application/csp-report or
    application/reports+json, which no default parser accepts."""

    media_type = "*/*"

    def parse(self, stream, media_type=None, parser_context=None):
        raw = stream.read(MAX_BODY + 1) if stream is not None else b""
        if len(raw) > MAX_BODY:
            raise TooLarge("Report too large.")
        try:
            return json.loads(raw.decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError):
            return None


class CspReportThrottle(SimpleRateThrottle):
    scope = "csp_report"
    DEFAULT_RATE = "60/min"

    def get_rate(self):
        # A settings module that lists its own rates without this scope
        # still gets a limit, never a 500.
        return self.THROTTLE_RATES.get(self.scope) or self.DEFAULT_RATE

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


def _clean_url(value) -> str:
    """Origin and path only. Keywords such as "inline" or "eval" stay."""
    text = str(value or "")[:500]
    if "://" not in text:
        return text.split("?")[0].split("#")[0][:60]
    parts = urlsplit(text)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"[:300]


def _reports(payload):
    if isinstance(payload, dict) and isinstance(payload.get("csp-report"), dict):
        body = payload["csp-report"]
        yield {
            "directive": body.get("effective-directive") or body.get("violated-directive"),
            "blocked": body.get("blocked-uri"),
            "document": body.get("document-uri"),
            "source": body.get("source-file"),
            "line": body.get("line-number"),
            "disposition": body.get("disposition"),
        }
    elif isinstance(payload, list):
        for item in payload[:MAX_REPORTS]:
            if not isinstance(item, dict) or item.get("type") != "csp-violation":
                continue
            body = item.get("body") if isinstance(item.get("body"), dict) else {}
            yield {
                "directive": body.get("effectiveDirective"),
                "blocked": body.get("blockedURL"),
                "document": body.get("documentURL") or item.get("url"),
                "source": body.get("sourceFile"),
                "line": body.get("lineNumber"),
                "disposition": body.get("disposition"),
            }


class CspReportView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    parser_classes = [ReportParser]
    throttle_classes = [CspReportThrottle]

    def post(self, request):
        for report in _reports(request.data):
            source = _clean_url(report["source"])
            line = report["line"] if isinstance(report["line"], int) else None
            logger.warning(
                "csp_violation directive=%s blocked=%s document=%s source=%s disposition=%s",
                str(report["directive"] or "?")[:60],
                _clean_url(report["blocked"]) or "?",
                _clean_url(report["document"]) or "?",
                f"{source}:{line}" if source and line is not None else (source or "?"),
                str(report["disposition"] or "report")[:10],
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
