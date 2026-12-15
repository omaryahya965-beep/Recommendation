/**
 * Security headers of the frontend (QA round 3 D12, review G5). Used by
 * next.config.ts; the policies and how to read the reports are documented
 * in docs/security-csp.md.
 *
 * Enforced on every page: no framing, no plugins, no <base> or form posts to
 * other origins, nosniff, a referrer policy and a permissions policy.
 *
 * The full Content-Security-Policy is sent as Report-Only, with script-src
 * 'self' and no 'unsafe-inline': Next.js inlines its bootstrap scripts, so
 * enforcing it needs per-request nonces (`enforcedPolicy`). Every violation
 * is reported to the API (`/api/csp-report/`) with `report-uri`. `report-to`
 * is not used: Chromium then ignores `report-uri`, and its Reporting API
 * batches reports and needs a CORS preflight to another origin (observed in
 * the e2e probe: no report arrived within 90 s; with `report-uri` alone it
 * arrived at once).
 */

/** Signed Cloudinary download links (images and PDFs open in the app). */
export const CLOUDINARY_ORIGINS = ["https://res.cloudinary.com", "https://api.cloudinary.com"];

function originOf(url: string | undefined): string {
  try {
    return new URL(url ?? "").origin;
  } catch {
    return "";
  }
}

/** Fails a Vercel build that has no API URL (it would ship a CSP and an app
 * pointing nowhere). Local and CI builds fall back like lib/api.ts. */
export function assertBuildEnv(env: Record<string, string | undefined>): void {
  if (env.VERCEL && !originOf(env.NEXT_PUBLIC_API_URL?.trim())) {
    throw new Error(
      "NEXT_PUBLIC_API_URL is missing or not a URL. Set it on the frontend Vercel project " +
        "(the backend origin, e.g. https://api.example.org) and build again. Without it the " +
        "Content-Security-Policy would drop the API from connect-src and CSP reports would go nowhere."
    );
  }
}

export function apiOriginFor(env: Record<string, string | undefined>): string {
  return originOf(env.NEXT_PUBLIC_API_URL?.trim()) || "http://127.0.0.1:8000";
}

export function cspReportUrl(apiOrigin: string): string {
  return `${apiOrigin}/api/csp-report/`;
}

function directives(apiOrigin: string, scriptSrc: string): string[] {
  const cloudinary = CLOUDINARY_ORIGINS.join(" ");
  return [
    "default-src 'self'",
    `script-src ${scriptSrc}`,
    "style-src 'self' 'unsafe-inline'",
    `img-src 'self' data: blob: ${cloudinary}`,
    "font-src 'self' data:",
    `connect-src 'self' ${apiOrigin} https://api.cloudinary.com`,
    `frame-src 'self' blob: ${cloudinary}`,
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ];
}

/** The policy browsers report against today. */
export function reportOnlyPolicy(apiOrigin: string): string {
  return [...directives(apiOrigin, "'self'"), `report-uri ${cspReportUrl(apiOrigin)}`].join("; ");
}

/** The policy to enforce once Next.js sends a nonce per request. */
export function enforcedPolicy(apiOrigin: string, nonce = "{NONCE}"): string {
  return [
    ...directives(apiOrigin, `'self' 'nonce-${nonce}' 'strict-dynamic'`),
    `report-uri ${cspReportUrl(apiOrigin)}`,
  ].join("; ");
}

/** Enforced today: cannot break the app. */
export const ENFORCED_TODAY = ["frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'", "form-action 'self'"].join("; ");

export function securityHeaders(env: Record<string, string | undefined>) {
  const api = apiOriginFor(env);
  return [
    { key: "Content-Security-Policy", value: ENFORCED_TODAY },
    { key: "Content-Security-Policy-Report-Only", value: reportOnlyPolicy(api) },
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "X-Frame-Options", value: "DENY" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    { key: "Permissions-Policy", value: "camera=(self), microphone=(), geolocation=(), payment=()" },
  ];
}
