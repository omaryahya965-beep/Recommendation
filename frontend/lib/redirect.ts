/**
 * Deep links through the login page (QA round 3, D27).
 *
 * A signed-out visit to a page goes to `/login?next=<path>`; after signing in
 * the user lands on that path. Only a same-origin, relative path is ever
 * followed: absolute URLs (https://…), protocol-relative paths (//host),
 * backslash tricks (/\host), schemes (javascript:) and control characters are
 * refused, so the parameter can never become an open redirect. A path outside
 * the signed-in role's own area falls back to the role's home.
 */
const BASE = "https://raqeeb.invalid";

export function safeNextPath(raw: string | null | undefined): string | null {
  if (!raw) return null;
  // Control characters and whitespace (tab, newline) are refused outright:
  // browsers strip some of them and "/\t/evil.com" becomes "//evil.com".
  if (/[\x00-\x1f\x7f\s\\]/.test(raw)) return null;
  if (!raw.startsWith("/") || raw.startsWith("//")) return null;
  let url: URL;
  try {
    url = new URL(raw, BASE);
  } catch {
    return null;
  }
  if (url.origin !== BASE) return null;
  const path = `${url.pathname}${url.search}${url.hash}`;
  if (url.pathname === "/login" || url.pathname.startsWith("/login/")) return null;
  return path;
}

/** The login page that brings the user back to `path` afterwards. */
export function loginUrl(path?: string | null): string {
  const next = safeNextPath(path);
  return next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login";
}

const ROLE_AREA: Record<string, string> = {
  audit: "/audit/",
  department_head: "/department/",
  employee: "/employee/",
  council: "/council/",
};

/** Where to go after signing in: the deep link if it is the role's own area. */
export function afterLogin(role: string, next: string | null | undefined, home: string): string {
  const path = safeNextPath(next);
  const area = ROLE_AREA[role];
  return path && area && path.startsWith(area) ? path : home;
}
