# Content-Security-Policy and security headers

Source of truth: `frontend/lib/securityHeaders.ts` (used by
`frontend/next.config.ts`) and `backend/apps/core/security.py` (API
responses). Unit test: `frontend/lib/securityHeaders.test.ts`; browser tests:
`frontend/e2e/qa3-security.spec.ts`, `frontend/e2e/review-g5.spec.ts`.

## What every page sends

| Header | Value | Effect |
|---|---|---|
| `Content-Security-Policy` (enforced) | `frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'` | The app cannot be shown inside an iframe on any site (including a municipal portal or intranet); no plugins; no `<base>` or form posts to other origins. |
| `Content-Security-Policy-Report-Only` | the full policy below, `script-src 'self'` | Nothing is blocked; each violation is reported. |
| `X-Frame-Options` | `DENY` | Same as `frame-ancestors 'none'`, for old browsers. |
| `X-Content-Type-Options` | `nosniff` | |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | |
| `Permissions-Policy` | `camera=(self), microphone=(), geolocation=(), payment=()` | The camera stays available for evidence photos. |

API responses under `/api/` get `default-src 'none'; frame-ancestors 'none';
base-uri 'none'; form-action 'none'`, nosniff, the referrer policy and
`X-Frame-Options: DENY` (not `/api/docs`). Protected files served locally keep
their own `sandbox` policy.

## The full policy (Report-Only today)

`<API>` is the origin of `NEXT_PUBLIC_API_URL`, read at build time.

```
default-src 'self';
script-src 'self';
style-src 'self' 'unsafe-inline';
img-src 'self' data: blob: https://res.cloudinary.com https://api.cloudinary.com;
font-src 'self' data:;
connect-src 'self' <API> https://api.cloudinary.com;
frame-src 'self' blob: https://res.cloudinary.com https://api.cloudinary.com;
worker-src 'self' blob:;
object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none';
report-uri <API>/api/csp-report/
```

`https://api.cloudinary.com` is in `img-src` and `frame-src` because the app
opens images and PDFs through signed Cloudinary download links served from
that host.

A Vercel build without a valid `NEXT_PUBLIC_API_URL` fails with a clear
message (`assertBuildEnv`), so the API origin can never be silently missing
from `connect-src` and `report-uri`.

## Where the reports go and how to read them

Browsers POST each violation to `<API>/api/csp-report/` (backend
`apps/core/csp_report.py`): no authentication, throttled per client IP
(`THROTTLE_CSP_REPORT`, default `60/min`), at most 64 KB per request. Each
report is one WARNING line on the `apps.core.csp` logger, without query
strings, fragments or script samples:

```
csp_violation directive=script-src-elem blocked=inline document=https://<app>/audit/dashboard source=?:? disposition=report
```

On Vercel: backend project → Logs (or Observability) → search
`csp_violation`. Group by `directive` and `blocked`. Expected today:
`script-src-elem blocked=inline` on every page (Next.js inline bootstrap);
anything else is a real finding.

Only `report-uri` is used. With `report-to` present, Chromium ignores
`report-uri` and uses the Reporting API, which batches reports and needs a
CORS preflight to another origin; in testing no report arrived within 90
seconds. `report-uri` reports arrive immediately in Chromium, Firefox and
Safari.

## Switching to enforcement

1. Add Next.js middleware that creates a nonce per request, sets the
   `x-nonce` request header and sends `Content-Security-Policy` built by
   `enforcedPolicy(apiOrigin, nonce)` (`script-src 'self' 'nonce-…'
   'strict-dynamic'`, everything else as above).
2. Read the nonce in the root layout and pass it to the inline theme script.
3. Keep the Report-Only header for a week alongside; read the reports.
4. Remove the Report-Only header.
