/**
 * QA round 3, group F: security headers (D12), no internal command names in
 * the reminder settings (D29), AI insights only where shown (D37).
 */
import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { signIn } from "./support/auth";
import { API_URL } from "./support/env";
import { setUiLocale } from "./support/qa";

test("D12 pages and the API send the security headers", async ({ page, request }) => {
  const response = await page.goto("/login");
  const headers = response!.headers();
  expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(headers["content-security-policy-report-only"]).toContain("script-src 'self'");
  const scriptSrc = headers["content-security-policy-report-only"].split(";").find((d) => d.trim().startsWith("script-src"))!;
  expect(scriptSrc).not.toContain("unsafe-inline");
  expect(headers["x-content-type-options"]).toBe("nosniff");
  expect(headers["x-frame-options"]).toBe("DENY");
  expect(headers["referrer-policy"]).toBe("strict-origin-when-cross-origin");
  expect(headers["x-powered-by"]).toBeUndefined();

  const api = await request.get(`${API_URL}/api/health/`);
  expect(api.headers()["content-security-policy"]).toContain("default-src 'none'");
  expect(api.headers()["x-content-type-options"]).toBe("nosniff");
});

test("D12 the app still works under the enforced policy (sign-in, pages, fonts)", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error" && !/Report Only/i.test(msg.text())) errors.push(msg.text());
  });
  await signIn(page, request, "audit");
  for (const url of ["/audit/dashboard", "/audit/recommendations", "/audit/reports", "/audit/analytics"]) {
    await page.goto(url);
    await expect(page.locator("main").first()).toBeVisible();
  }
  const fontsLoaded = await page.evaluate(async () => {
    await document.fonts.ready;
    return [...document.fonts].some((font) => font.status === "loaded");
  });
  expect(fontsLoaded).toBe(true);
  expect(errors).toEqual([]);
});

test("D37 AI insights are requested only where they are shown", async ({ page, request }) => {
  const calls: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("/api/ai/dashboard/insights/")) calls.push(new URL(req.url()).pathname);
  });
  await signIn(page, request, "audit");
  for (const url of ["/audit/dashboard", "/audit/recommendations", "/audit/reports", "/audit/notifications"]) {
    await page.goto(url);
    await page.waitForLoadState("networkidle");
  }
  expect(calls).toEqual([]);
});

for (const [locale, T] of [["ar", AR], ["en", EN]] as const) {
  test(`D29 reminder settings never show internal command names (${locale})`, async ({ page, request }) => {
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await page.goto("/audit/settings/reminders");
    await expect(page.locator("main").first()).toBeVisible();
    const text = await page.locator("main").innerText();
    expect(text).not.toMatch(/ensure_reminder_defaults|--apply|manage\.py/);
    expect(T.reminders.missingDefaults).not.toMatch(/ensure_reminder_defaults|--apply/);
  });
}
