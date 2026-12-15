/**
 * QA round 3, group E: layout with the LONGEST real labels (D4/D9, D30, D31,
 * D32, D33, D38) and copy (D10, D11, D34, D35). DOM and bounding-box
 * assertions only; no image baselines.
 *
 * Round 2's layout tests passed locally and failed live because the local
 * data never held the longest English status labels or month names. The rows
 * come from `e2e_longest_rows`: every status (both closed resolutions) twice,
 * deadlines on 28 September / 28 August, overdue, due-soon and late-response
 * chips, legacy-style rows without optional history.
 */
import { expect, test } from "@playwright/test";

import { ROLE_LABELS, T as AR } from "../lib/i18n/ar";
import { ROLE_LABELS as ROLE_LABELS_EN, T as EN } from "../lib/i18n/en";
import { apiGet, apiLogin, apiPost } from "./support/api";
import { signIn } from "./support/auth";
import { API_URL } from "./support/env";
import { manage } from "./support/hostile";
import { expectNoHorizontalScroll } from "./support/layout";
import { TABLE_PROBE } from "./support/tables";
import { caseAfterPartialVerification, setUiLocale } from "./support/qa";
import { openCase, openSection } from "./support/workspace";

interface Longest {
  report: number;
  recommendations: number[];
  late_report: number;
  late: number[];
}

let longest: Longest | null = null;
function longestRows(): Longest {
  if (!longest) longest = JSON.parse(manage("e2e_longest_rows").trim().split("\n").pop()!) as Longest;
  return longest;
}

const LOCALES = [["ar", AR], ["en", EN]] as const;

for (const width of [1280, 1440]) {
  for (const [locale] of LOCALES) {
    test(`D4/D9 tables at ${width}px (${locale}): one-line pills and dates, whole headers, equal rows`, async ({ page, request }) => {
      const rows = longestRows();
      await page.setViewportSize({ width, height: 900 });
      await setUiLocale(page, locale);
      const longestStatuses = "partial,returned_insufficient,closure_review,pending_closure_council,action_plan_required,closed";
      for (const [who, url] of [
        ["audit", `/audit/recommendations?report=${rows.report}`],
        ["audit", `/audit/recommendations?report=${rows.report}&status__in=${longestStatuses}`],
        ["head", `/department/recommendations?report=${rows.report}&status__in=${longestStatuses}`],
        ["audit", "/audit/reports"],
        ["council", "/council/pending-approvals"],
      ] as const) {
        await signIn(page, request, who);
        await page.goto(url);
        await expect(page.locator("main").first()).toBeVisible();
        await page.waitForLoadState("networkidle");
        const tables = await page.evaluate(TABLE_PROBE);
        for (const table of tables) expect(table.issues, `${who} ${url}`).toEqual([]);
        // A full page of realistic rows (the register shows 25 per page).
        if (url.includes("recommendations")) expect(tables[0]?.rows ?? 0, url).toBeGreaterThanOrEqual(url.includes("status__in") ? 12 : 25);
        await expectNoHorizontalScroll(page);
      }
    });
  }
}

for (const width of [375, 768, 1024]) {
  test(`D4/D38 below 1280px (${width}px): card lists, no sideways scroll`, async ({ page, request }) => {
    const rows = longestRows();
    await page.setViewportSize({ width, height: 900 });
    for (const [locale] of LOCALES) {
      await setUiLocale(page, locale);
      await signIn(page, request, "audit");
      for (const url of [`/audit/recommendations?report=${rows.report}`, "/audit/analytics"]) {
        await page.goto(url);
        await page.waitForLoadState("networkidle");
        await expectNoHorizontalScroll(page);
        const scrolling = await page.evaluate(() =>
          [...document.querySelectorAll("main table")]
            .filter((t) => t.getBoundingClientRect().width > 0)
            .filter((t) => t.scrollWidth > t.parentElement!.clientWidth + 1).length
        );
        expect(scrolling, `${locale} ${url}`).toBe(0);
      }
      // D32: no compact toggle where the card list is the only view.
      await page.goto(`/audit/recommendations?report=${rows.report}`);
      await expect(page.getByTestId("view-toggle")).toBeHidden();
    }
  });
}

test("D32 the view toggle is offered where the table exists", async ({ page, request }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, request, "audit");
  await page.goto("/audit/recommendations");
  await expect(page.getByTestId("view-toggle")).toBeVisible();
});

for (const width of [375, 768, 1024, 1440]) {
  for (const [locale] of LOCALES) {
    test(`D30 every "how is this calculated" tooltip is inside the viewport (${width}px, ${locale})`, async ({ page, request }) => {
      await page.setViewportSize({ width, height: 800 });
      await setUiLocale(page, locale);
      for (const [who, url] of [["audit", "/audit/analytics"], ["head", "/department/analytics"]] as const) {
        await signIn(page, request, who);
        await page.goto(url);
        const hints = page.getByRole("button", { name: (locale === "ar" ? AR : EN).insights.howCalculated });
        await expect(hints.first()).toBeVisible();
        const count = await hints.count();
        for (let i = 0; i < count; i += 1) {
          await hints.nth(i).scrollIntoViewIfNeeded();
          await hints.nth(i).click();
          const tip = page.getByTestId("definition-tooltip");
          await expect(tip).toBeVisible();
          const box = (await tip.boundingBox())!;
          expect(box.x, `hint ${i}`).toBeGreaterThanOrEqual(0);
          expect(box.y, `hint ${i}`).toBeGreaterThanOrEqual(0);
          expect(box.x + box.width, `hint ${i}`).toBeLessThanOrEqual(width);
          expect(box.y + box.height, `hint ${i}`).toBeLessThanOrEqual(800);
          await page.keyboard.press("Escape");
        }
      }
    });
  }
}

test("D31 the late-response chip stays inside its card at 375px (en)", async ({ page, request }) => {
  const rows = longestRows();
  await page.setViewportSize({ width: 375, height: 800 });
  await setUiLocale(page, "en");
  await signIn(page, request, "audit");
  await page.goto(`/audit/recommendations?report=${rows.late_report}`);
  const card = page.locator("main li").filter({ hasText: "E2E-LONGEST late response" }).first();
  const chip = card.getByText(EN.workflow.responseLate).first();
  await expect(chip).toBeVisible();
  const c = (await card.boundingBox())!;
  const b = (await chip.locator("xpath=..").boundingBox())!;
  expect(b.x).toBeGreaterThanOrEqual(c.x - 0.5);
  expect(b.x + b.width).toBeLessThanOrEqual(c.x + c.width + 0.5);
  await expectNoHorizontalScroll(page);
});

test("D33 the priority score reads as a score out of 100, not completion", async ({ page, request }) => {
  const rows = longestRows();
  await page.setViewportSize({ width: 1024, height: 900 });
  await setUiLocale(page, "en");
  await signIn(page, request, "audit");
  await page.goto(`/audit/recommendations?report=${rows.report}`);
  const score = page.getByTestId("priority-score").first();
  await expect(score).toHaveText(/^\d{1,3} \/ 100$/);
  await expect(page.getByText(EN.common.auditPriorityScore, { exact: true }).first()).toBeVisible();
  await expect(score.locator("xpath=..").getByRole("progressbar")).toHaveCount(0);
});

for (const [locale, T, roles] of [["ar", AR, ROLE_LABELS], ["en", EN, ROLE_LABELS_EN]] as const) {
  test(`D10 one source for who acts at the council gate (${locale})`, async ({ page, request }) => {
    const { body: depts } = await apiGet<{ results: { id: number }[] }>(request, "audit", "/api/departments/");
    const { body: report } = await apiPost<{ id: number }>(request, "audit", "/api/reports/", {
      title: `QA3 gate ${Date.now()}`, department: depts.results[0].id, engagement_type: "assurance",
    });
    const { body: rec } = await apiPost<{ id: number }>(request, "audit", "/api/recommendations/", { report: report.id, text: "QA3 gate", risk_level: "low" });
    await apiPost(request, "audit", `/api/reports/${report.id}/submit-to-department/`);
    await apiPost(request, "head", `/api/recommendations/${rec.id}/respond/`, { decision: "agree", justification: "ok" });
    await apiPost(request, "audit", `/api/recommendations/${rec.id}/review/`, { accept: true });
    const { body } = await apiGet<{ status: string; workflow: { waiting_on: string } }>(request, "audit", `/api/recommendations/${rec.id}/`);
    expect([body.status, body.workflow.waiting_on]).toEqual(["pending_council", "audit"]);
    await setUiLocale(page, locale);
    await signIn(page, request, "head");
    await openCase(page, "department_head", rec.id);
    await expect(page.getByTestId("case-responsible")).toHaveText(roles.audit);
    await expect(page.getByText(T.workflow.waitingToday.replace("{who}", T.workflow.waitingOn.audit)).first()).toBeVisible();
  });
}

test("D11 a legacy Arabic notification reads in the right order in the English UI", async ({ page, request }) => {
  const rows = longestRows();
  manage("shell", "-c", `from apps.notifications.models import Notification; from apps.accounts.models import User; u = User.objects.get(username="audit1"); Notification.objects.create(user=u, recommendation_id=${rows.recommendations[0]}, type="status_change", message="REC-${String(rows.recommendations[0]).padStart(4, "0")} - أعاد المجلس فتح التوصية لإجراء إضافي.")`);
  await setUiLocale(page, "en");
  await signIn(page, request, "audit");
  await page.goto("/audit/notifications");
  const text = page.locator("main [dir=auto]").filter({ hasText: "أعاد المجلس" }).first();
  await expect(text).toBeVisible();
  await expect(text.locator("bdi[dir=ltr]").first()).toHaveText(`REC-${String(rows.recommendations[0]).padStart(4, "0")}`);
});

test("D34 + D35 the delete dialog names the file; assessed evidence is labelled neutrally", async ({ page, request }) => {
  const id = await caseAfterPartialVerification(request);
  // A new, unassessed file to delete.
  const session = await apiLogin(request, "employee");
  const up = await request.post(`${API_URL}/api/recommendations/${id}/evidence/`, {
    headers: { Authorization: `Bearer ${session.access}` },
    multipart: { file: { name: "to-delete.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4 d") }, notes: "x" },
  });
  expect(up.status()).toBe(200);
  await signIn(page, request, "employee");
  await openCase(page, "employee", id);
  await openSection(page, "evidence");
  await expect(page.getByText(AR.evidenceRegister.statusRejected).filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByText("ضمن تحقق مرفوض")).toHaveCount(0);
  const item = page.getByTestId("evidence-item").filter({ hasText: "to-delete", visible: true }).first();
  await item.getByRole("button", { name: AR.evidenceRegister.deleteFile }).first().click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText(/to-delete.*\.pdf/);
});
