/**
 * QA round 3, group D: validation and form UX, in the browser.
 * D2, D5, D6, D7, D8, D13, D14, D15, D16, D20, D21, D23, D25, D27.
 * DOM, URL and network assertions only.
 */
import { expect, test, type Page } from "@playwright/test";

import { T } from "../lib/i18n/ar";
import { apiGet, apiPost } from "./support/api";
import { signIn } from "./support/auth";
import { ALL_CRITERIA_YES, caseAwaitingVerification, caseInPlanStage } from "./support/qa";
import { actionPanel, expectStatus, openCase, openSection } from "./support/workspace";

const fill = (template: string, params: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, key: string) => String(params[key] ?? ""));

async function wizardToPriority(page: Page) {
  await page.goto("/audit/recommendations/new?report=5");
  await page.locator("textarea").first().fill("وضع قائم للاختبار");
  await page.getByRole("button", { name: T.create.next, exact: true }).click();
  return page.locator('input[name="priority_score_text"]');
}

test("D2 priority: inline error, no coercion, Next disabled until fixed", async ({ page, request }) => {
  await signIn(page, request, "audit");
  const priority = await wizardToPriority(page);
  const next = page.getByRole("button", { name: T.create.next, exact: true });
  for (const bad of ["101", "-5", "4.5", "abc", ""]) {
    await priority.fill(bad);
    await expect(priority).toHaveValue(bad);
    await expect(page.locator("#priority-error")).toHaveText(
      bad ? fill(T.validation.range, { min: 0, max: 100 }) : fill(T.validation.requiredField, { field: T.create.priorityScore })
    );
    await expect(next).toBeDisabled();
  }
  await priority.fill("85");
  await expect(page.locator("#priority-error")).toHaveCount(0);
  await expect(next).toBeEnabled();
});

test("D13 review step: one deadline label, no stray '.:'", async ({ page, request }) => {
  await signIn(page, request, "audit");
  await wizardToPriority(page);
  const next = page.getByRole("button", { name: T.create.next, exact: true });
  await next.click();
  await page.locator("textarea").first().fill("نص التوصية للاختبار");
  await next.click();
  await expect(page.getByText(T.reportView.responseDeadline).first()).toBeVisible();
  await expect(page.getByText(T.common.targetDate, { exact: true })).toHaveCount(0);
  expect(await page.locator("main").innerText()).not.toContain(".:");
});

test("D5 native validation messages are in the UI language", async ({ page, request }) => {
  await signIn(page, request, "audit");
  await page.goto("/audit/reports/new");
  const title = page.locator('input[required]').first();
  const message = await title.evaluate((el: HTMLInputElement) => {
    el.value = "";
    el.reportValidity();
    return el.validationMessage;
  });
  expect(message).toBe(T.validation.required);
});

test("D23 report title: live counter and inline error before submit", async ({ page, request }) => {
  await signIn(page, request, "audit");
  await page.goto("/audit/reports/new");
  const title = page.locator('input[required]').first();
  await title.fill("ت".repeat(332));
  await expect(page.getByText("332 / 255")).toBeVisible();
  await expect(page.getByText(fill(T.validation.tooLongField, { field: T.reports.reportTitle, count: 332, max: 255 }))).toBeVisible();
  await expect(page.locator('form button[type="submit"]')).toBeDisabled();
});

test("D21 the wizard does not open for a ratified report", async ({ page, request }) => {
  const { body } = await apiGet<{ results: { id: number; status: string }[] }>(request, "audit", "/api/reports/?status=ratified");
  const ratified = body.results[0].id;
  await signIn(page, request, "audit");
  await page.goto(`/audit/recommendations/new?report=${ratified}`);
  await expect(page).toHaveURL(new RegExp(`/audit/reports/${ratified}\\?notice=report_locked`));
  await expect(page.getByTestId("report-notice")).toHaveText(T.apiErrors.codes.report_locked);
});

test("D20 report search: RPT-5 and 5 are report 5 only", async ({ page, request }) => {
  // Make sure some other report number contains a 5 (15, 25, ...).
  const { body: depts } = await apiGet<{ results: { id: number }[] }>(request, "audit", "/api/departments/");
  for (let i = 0; i < 11; i += 1) {
    const { body } = await apiPost<{ id: number }>(request, "audit", "/api/reports/", {
      title: `QA3 search ${i} ${Date.now()}`, department: depts.results[0].id, engagement_type: "assurance",
    });
    if (body.id !== 5 && String(body.id).includes("5")) break;
  }
  await signIn(page, request, "audit");
  await page.goto("/audit/reports");
  const search = page.getByPlaceholder(T.reports.searchPlaceholder);
  for (const term of ["RPT-5", "RPT-0005", "5"]) {
    await search.fill(term);
    const rows = page.locator("tbody tr");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("RPT-0005");
  }
});

test("D15 + D14 slider: every key press counts, one save, live label, readable history", async ({ page, request }) => {
  // Its own case: a fresh plan with one step at 0%, assigned to emp_finance1.
  const id = await caseInPlanStage(request);
  const { body: emps } = await apiGet<{ results: { id: number; username: string }[] }>(request, "head", "/api/employees/");
  await apiPost(request, "head", `/api/recommendations/${id}/action-plan/`, {
    responsible_employee: emps.results.find((e) => e.username === "emp_finance1")!.id,
    target_date: new Date(Date.now() + 30 * 86_400_000).toISOString().slice(0, 10),
    steps: [{ title: "QA3 slider step" }],
  });
  await apiPost(request, "audit", `/api/recommendations/${id}/action-plan/review/`, { accept: true });
  const { body: rec } = await apiGet<{ action_plan: { steps: { id: number }[] } }>(request, "employee", `/api/recommendations/${id}/`);
  const step = rec.action_plan.steps[0];
  const posts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes(`/steps/${step.id}/progress/`)) posts.push(req.postData() ?? "");
  });
  await signIn(page, request, "employee");
  await openCase(page, "employee", id);
  const slider = actionPanel(page).locator('input[type="range"]').first();
  await slider.focus();
  // ArrowUp always increases; in RTL ArrowRight moves toward the minimum (on the right).
  for (let i = 0; i < 5; i += 1) await page.keyboard.press("ArrowUp");
  await expect(slider).toHaveValue("50");
  await expect(slider).toBeFocused();
  await expect(actionPanel(page).getByText(T.plan.active).first()).toBeVisible();
  await expect.poll(() => posts.length, { timeout: 10_000 }).toBe(1);
  expect(JSON.parse(posts[0])).toEqual({ progress_percent: 50 });
  await page.waitForTimeout(1500);
  expect(posts).toHaveLength(1);

  await openSection(page, "history");
  await page.getByRole("button", { name: T.trail.showMetadata }).first().click();
  const history = await page.locator("#section-history").innerText();
  for (const raw of ["is_done", "progress_percent", "step_id"]) expect(history).not.toContain(raw);
});

test("D7 a 0-byte file is refused at selection, in Arabic", async ({ page, request }) => {
  const { body } = await apiGet<{ results: { id: number }[] }>(request, "employee", "/api/recommendations/?status=in_progress");
  await signIn(page, request, "employee");
  await openCase(page, "employee", body.results[0].id);
  await actionPanel(page).locator('input[type="file"]').first().setInputFiles({ name: "empty.pdf", mimeType: "application/pdf", buffer: Buffer.alloc(0) });
  await expect(actionPanel(page).getByRole("alert").filter({ hasText: fill(T.validation.emptyFile, { name: "empty.pdf" }) })).toBeVisible();
});

test("D6 whitespace-only notes: the error names the field; the label shows *", async ({ page, request }) => {
  const id = await caseAwaitingVerification(request);
  // Back to the head: the employee resubmits after an audit return.
  await apiPost(request, "audit", `/api/recommendations/${id}/verify/`, {
    decision: "partial", rejected_items: "x", rejection_reason: "y", required_action: "z",
    action_deadline: new Date(Date.now() + 9 * 86_400_000).toISOString().slice(0, 10),
  });
  await apiPost(request, "employee", `/api/recommendations/${id}/mark-implemented/`);
  await signIn(page, request, "head");
  await openCase(page, "department_head", id);
  const panel = actionPanel(page);
  await expect(panel.getByText(`${T.common.notes} *`, { exact: false }).first()).toBeVisible();
  await panel.locator("textarea").last().fill("    ");
  await panel.getByRole("button", { name: T.case.headReviewReject, exact: true }).click();
  await expect(panel.getByText(fill(T.validation.requiredField, { field: T.common.notes }))).toBeVisible();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
});

test("D8 after a return the head edits the previous response", async ({ page, request }) => {
  const { body: depts } = await apiGet<{ results: { id: number }[] }>(request, "audit", "/api/departments/");
  const { body: report } = await apiPost<{ id: number }>(request, "audit", "/api/reports/", {
    title: `QA3 prefill ${Date.now()}`, department: depts.results[0].id, engagement_type: "assurance",
  });
  const { body: rec } = await apiPost<{ id: number }>(request, "audit", "/api/recommendations/", { report: report.id, text: "QA3 prefill", risk_level: "low" });
  await apiPost(request, "audit", `/api/reports/${report.id}/submit-to-department/`);
  await apiPost(request, "head", `/api/recommendations/${rec.id}/respond/`, { decision: "agree", justification: "الرد الأول للدائرة" });
  await apiPost(request, "audit", `/api/recommendations/${rec.id}/review/`, { accept: false, notes: "حددوا الموعد" });
  await signIn(page, request, "head");
  await openCase(page, "department_head", rec.id);
  await expect(page.getByTestId("response-prefilled")).toBeVisible();
  await expect(actionPanel(page).locator("textarea").filter({ hasText: "الرد الأول للدائرة" })).toHaveCount(1);
});

test("D16 password confirmation mismatch is shown at the field", async ({ page, request }) => {
  await signIn(page, request, "audit");
  await page.goto("/audit/profile");
  await page.getByRole("button", { name: T.profile.changePassword }).click();
  const fields = page.locator('input[type="password"]');
  await fields.nth(1).fill("NewPass@2026x");
  await fields.nth(2).fill("NewPass@2026y");
  await expect(page.getByText(T.validation.mismatch)).toBeVisible();
  await fields.nth(2).fill("NewPass@2026x");
  await expect(page.getByText(T.validation.mismatch)).toHaveCount(0);
});

test("D25 the closure referral is confirmed first", async ({ page, request }) => {
  const id = await caseAwaitingVerification(request);
  await apiPost(request, "audit", `/api/recommendations/${id}/verify/`, { decision: "sufficient", criteria: ALL_CRITERIA_YES });
  await signIn(page, request, "audit");
  await openCase(page, "audit", id);
  await actionPanel(page).getByRole("button", { name: T.verify.submitForClosure }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText(T.verify.confirmReferral);
  await expectStatus(request, id, "closure_review");
  await dialog.getByRole("button", { name: T.verify.submitForClosure }).click();
  await expectStatus(request, id, "pending_closure_council");
});

test("D27 a deep link survives login; open redirects are refused", async ({ page, request }) => {
  const id = await caseInPlanStage(request);
  await page.goto(`/audit/recommendations/${id}`);
  await expect(page).toHaveURL(new RegExp(`/login\\?next=%2Faudit%2Frecommendations%2F${id}`));
  await page.locator("#login-username").fill("audit1");
  await page.locator("#login-password").fill("E2e@12345");
  await page.getByRole("button", { name: T.login.submit }).click();
  await expect(page).toHaveURL(new RegExp(`/audit/recommendations/${id}$`));

  for (const evil of ["https://evil.example/", "//evil.example/", "/\\evil.example"]) {
    await page.evaluate(() => window.localStorage.clear());
    await page.goto(`/login?next=${encodeURIComponent(evil)}`);
    await loginViaUIOnPage(page);
    await expect(page).toHaveURL(/\/audit\/dashboard$/);
  }
});

async function loginViaUIOnPage(page: Page) {
  await page.locator("#login-username").fill("audit1");
  await page.locator("#login-password").fill("E2e@12345");
  await page.getByRole("button", { name: T.login.submit }).click();
}

