"""Security headers on API responses (QA round 3, D12).

The API returns JSON (and protected files, which carry their own sandbox
policy). A browser never needs to run anything from it, so every /api/
response gets the strictest Content-Security-Policy, plus nosniff, a
referrer policy and no framing, in every environment (production already sets
the last three globally through Django's SecurityMiddleware). The admin and
the API docs keep Django's defaults: they render HTML with their own assets.
"""
from __future__ import annotations

API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


class ApiSecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/api/") and not request.path.startswith("/api/docs"):
            # A file response may already carry a stricter, specific policy.
            response.headers.setdefault("Content-Security-Policy", API_CSP)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            response.headers.setdefault("X-Frame-Options", "DENY")
        return response
