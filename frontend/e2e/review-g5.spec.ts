/**
 * Review G5 (finding 10): the Report-Only policy reports to the API, and
 * signed Cloudinary links are allowed for images and frames. DOM, header and
 * API assertions only.
 */
import { expect, test } from "@playwright/test";

import { API_URL } from "./support/env";

test("G5 the Report-Only policy names the API collector and Cloudinary", async ({ page }) => {
  const response = await page.goto("/login");
  const headers = response!.headers();
  const policy = headers["content-security-policy-report-only"];
  expect(policy).toContain(`report-uri ${API_URL}/api/csp-report/`);
  expect(policy).not.toContain("report-to");
  const img = policy.split("; ").find((d) => d.startsWith("img-src "))!;
  const frame = policy.split("; ").find((d) => d.startsWith("frame-src "))!;
  expect(img).toContain("https://api.cloudinary.com");
  expect(frame).toContain("https://api.cloudinary.com");
});

test("G5 the browser raises Report-Only violations (sent to the collector)", async ({ page }) => {
  // Reports are posted by the browser itself, outside the page's network
  // events; delivery is checked in the API log (docs/security-csp.md). Here:
  // the violations exist, are report-only, and nothing is blocked.
  await page.addInitScript(() => {
    (window as unknown as { __csp: string[] }).__csp = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      (window as unknown as { __csp: string[] }).__csp.push(`${event.disposition}:${event.effectiveDirective}`);
    });
  });
  await page.goto("/login");
  await expect(page.locator("form")).toBeVisible();
  const seen = await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp);
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every((item) => item.startsWith("report:"))).toBe(true);
});

test("G5 the collector accepts a report without credentials and refuses GET", async ({ request }) => {
  const res = await request.post(`${API_URL}/api/csp-report/`, {
    headers: { "Content-Type": "application/csp-report" },
    data: JSON.stringify({ "csp-report": { "effective-directive": "img-src", "blocked-uri": "https://x.example/a?b=c" } }),
  });
  expect(res.status()).toBe(204);
  expect((await request.get(`${API_URL}/api/csp-report/`)).status()).toBe(405);
});
