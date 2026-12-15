"""Review finding 10 (G5): the Report-Only CSP reports somewhere.

`POST /api/csp-report/` takes browser violation reports in both formats
(`report-uri`: application/csp-report, `report-to`:
application/reports+json), without authentication, rate-limited per client,
size-limited, and logs only the directive and the origin/path of the URLs
(never query strings, never the page content).
"""
import json

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

URL = "/api/csp-report/"

LEGACY = {
    "csp-report": {
        "document-uri": "https://app.example.org/audit/recommendations/12?token=SECRET",
        "violated-directive": "script-src-elem",
        "effective-directive": "script-src-elem",
        "blocked-uri": "inline",
        "source-file": "https://app.example.org/_next/static/chunks/app.js?v=1",
        "line-number": 7,
        "script-sample": "alert(document.cookie)",
    }
}
REPORTING_API = [
    {
        "type": "csp-violation",
        "url": "https://app.example.org/login?next=/audit/x",
        "body": {
            "documentURL": "https://app.example.org/login?next=/audit/x",
            "effectiveDirective": "img-src",
            "blockedURL": "https://evil.example.com/pixel.gif?id=42",
            "sample": "",
        },
    }
]


class CspReportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def post(self, body, content_type="application/csp-report"):
        return self.client.generic("POST", URL, json.dumps(body), content_type=content_type)

    def test_legacy_report_is_accepted_and_logged_without_query_or_sample(self):
        with self.assertLogs("apps.core.csp", level="WARNING") as logs:
            res = self.post(LEGACY)
        self.assertEqual(res.status_code, 204)
        line = logs.output[0]
        self.assertIn("directive=script-src-elem", line)
        self.assertIn("blocked=inline", line)
        self.assertIn("document=https://app.example.org/audit/recommendations/12", line)
        self.assertIn("source=https://app.example.org/_next/static/chunks/app.js:7", line)
        self.assertNotIn("SECRET", line)
        self.assertNotIn("cookie", line)

    def test_reporting_api_batch_is_accepted(self):
        with self.assertLogs("apps.core.csp", level="WARNING") as logs:
            res = self.post(REPORTING_API, content_type="application/reports+json")
        self.assertEqual(res.status_code, 204)
        self.assertIn("directive=img-src", logs.output[0])
        self.assertIn("blocked=https://evil.example.com", logs.output[0])
        self.assertNotIn("id=42", logs.output[0])
        self.assertNotIn("next=", logs.output[0])

    def test_no_authentication_needed_and_get_is_refused(self):
        self.assertEqual(self.post(LEGACY).status_code, 204)
        self.assertEqual(self.client.get(URL).status_code, 405)

    def test_garbage_and_oversized_bodies_are_ignored(self):
        res = self.client.generic("POST", URL, "not json", content_type="application/csp-report")
        self.assertEqual(res.status_code, 204)
        res = self.client.generic("POST", URL, "x" * 70_000, content_type="application/csp-report")
        self.assertEqual(res.status_code, 413)

    def test_rate_limited_per_client(self):
        from unittest import mock

        from apps.core.csp_report import CspReportThrottle

        with mock.patch.object(CspReportThrottle, "get_rate", return_value="3/min"):
            codes = [self.post(LEGACY).status_code for _ in range(5)]
        self.assertEqual(codes[:3], [204, 204, 204])
        self.assertEqual(codes[3:], [429, 429])
