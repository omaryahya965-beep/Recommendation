/**
 * QA round 3, group A: process integrity in the UI (D19, D24, D26, D3, D1, D36).
 * DOM and API assertions only.
 */
import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { apiGet, apiPost } from "./support/api";
import { signIn } from "./support/auth";
import {
  ALL_CRITERIA_YES,
  answerAllCriteria,
  caseAfterPartialVerification,
  caseAwaitingVerification,
  caseInPlanStage,
  setUiLocale,
} from "./support/qa";
import { actionPanel, openCase, openSection } from "./support/workspace";

const LOCALES = [["ar", AR], ["en", EN]] as const;

for (const [locale, T] of LOCALES) {
  test(`D19 Sufficient needs every criterion; referral needs all Yes (${locale})`, async ({ page, request }) => {
    const id = await caseAwaitingVerification(request);
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await openCase(page, "audit", id);
    const submit = page.getByRole("button", { name: T.verify.submit, exact: true });
    await expect(submit).toBeDisabled();
    await expect(page.getByTestId("criteria-unanswered")).toContainText(T.checklist.executed);

    await answerAllCriteria(page, T.checklist.yes);
    await expect(page.getByTestId("criteria-unanswered")).toHaveCount(0);
    const referral = page.getByLabel(T.verify.sendToCouncil);
    await expect(referral).toBeEnabled();
    await expect(referral).toBeChecked();

    // One "No": G1 (review finding 1) — Sufficient itself is refused and says why.
    await page.getByRole("group", { name: T.checklist.effect }).getByRole("button", { name: T.checklist.no, exact: true }).click();
    await expect(page.getByTestId("criteria-unanswered")).toContainText(T.checklist.effect);
    await expect(submit).toBeDisabled();
  });
}

test("D19 the API refuses Sufficient + referral with nothing assessed", async ({ request }) => {
  const id = await caseAwaitingVerification(request);
  const res = await apiPost<{ code: string; params: { criteria: string[] } }>(request, "audit", `/api/recommendations/${id}/verify/`, {
    decision: "sufficient", notes: "", criteria: {}, send_to_council: true,
  });
  expect(res.status).toBe(409);
  expect(res.body.code).toBe("criteria_unanswered");
  expect(res.body.params.criteria).toHaveLength(6);
  expect(AR.apiErrors.codes.criteria_unanswered).toBeTruthy();
  expect(EN.apiErrors.codes.criteria_unanswered).toBeTruthy();
});

test("D24 rejected items are shown at the action for the employee and the head", async ({ page, request }) => {
  const id = await caseAfterPartialVerification(request);
  await signIn(page, request, "employee");
  await openCase(page, "employee", id);
  await expect(actionPanel(page).getByTestId("outstanding-rejected-items")).toHaveText("x");
  await apiPost(request, "employee", `/api/recommendations/${id}/mark-implemented/`);
  await signIn(page, request, "head");
  await openCase(page, "department_head", id);
  await expect(actionPanel(page).getByTestId("outstanding-rejected-items")).toHaveText("x");
});

for (const [locale, T] of LOCALES) {
  test(`D26 close -> reopen -> resubmit -> close (${locale})`, async ({ page, request }) => {
    const id = await caseAwaitingVerification(request);
    const referral = await apiPost(request, "audit", `/api/recommendations/${id}/verify/`, {
      decision: "sufficient", criteria: ALL_CRITERIA_YES, send_to_council: true,
    });
    expect(referral.status).toBe(200);
    const reopen = await apiPost(request, "council", `/api/recommendations/${id}/council-closure/`, {
      accept: false, notes: "أرفقوا المحضر الموقّع",
    });
    expect(reopen.status).toBe(200);

    await setUiLocale(page, locale);
    await signIn(page, request, "head");
    await openCase(page, "department_head", id);
    await expect(page.getByText(T.caseView.people.reopener).first()).toBeVisible();
    await expect(page.getByText(T.caseView.people.closer, { exact: true })).toHaveCount(0);
    // Case completion counts the council's request as open work (2 steps + 1).
    await expect(page.locator("p").filter({ hasText: T.case.progress }).first()).toContainText("67%");
    const { body: api } = await apiGet<{ workflow: { completion: number } }>(request, "head", `/api/recommendations/${id}/`);
    expect(api.workflow.completion).toBe(67);
    await openSection(page, "decisions");
    const first = page.getByTestId("decisions-list").locator("li").first();
    await expect(first).toHaveAttribute("data-outcome", "reopened");
    await expect(first).toContainText(T.caseView.decisionTitles.closure_council_reopened);
    await expect(first).toContainText("أرفقوا المحضر الموقّع");

    // Resubmitted and closed again: the closure is now the latest decision.
    await apiPost(request, "employee", `/api/recommendations/${id}/mark-implemented/`);
    await apiPost(request, "head", `/api/recommendations/${id}/review-implementation/`, { accept: true });
    await apiPost(request, "audit", `/api/recommendations/${id}/verify/`, {
      decision: "sufficient", criteria: ALL_CRITERIA_YES, send_to_council: true,
    });
    const close = await apiPost(request, "council", `/api/recommendations/${id}/council-closure/`, { accept: true, notes: "" });
    expect(close.status).toBe(200);
    await openCase(page, "department_head", id);
    await expect(page.getByText(T.caseView.people.closer, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(T.caseView.people.reopener)).toHaveCount(0);
  });
}

test("D3 an audit return appears in the decisions panel", async ({ page, request }) => {
  const { body: depts } = await apiGet<{ results: { id: number }[] }>(request, "audit", "/api/departments/");
  const { body: report } = await apiPost<{ id: number }>(request, "audit", "/api/reports/", {
    title: `QA3 return ${Date.now()}`, department: depts.results[0].id, engagement_type: "assurance",
  });
  const { body: rec } = await apiPost<{ id: number }>(request, "audit", "/api/recommendations/", {
    report: report.id, text: "QA3 return case", risk_level: "low",
  });
  await apiPost(request, "audit", `/api/reports/${report.id}/submit-to-department/`);
  await apiPost(request, "head", `/api/recommendations/${rec.id}/respond/`, { decision: "agree", justification: "ok" });
  const back = await apiPost(request, "audit", `/api/recommendations/${rec.id}/review/`, { accept: false, notes: "سمّوا الموظف المسؤول" });
  expect(back.status).toBe(200);
  await signIn(page, request, "head");
  await openCase(page, "department_head", rec.id);
  await openSection(page, "decisions");
  const item = page.getByTestId("decisions-list").locator("li").first();
  await expect(item).toHaveAttribute("data-kind", "response_review");
  await expect(item).toContainText("سمّوا الموظف المسؤول");
});

test("D1 the audit badge equals the dashboard's awaiting tile", async ({ request }) => {
  await caseInPlanStage(request);
  const { body: nav } = await apiGet<{ recommendations: number }>(request, "audit", "/api/nav-counts/");
  const { body: dash } = await apiGet<{ action_center: Record<string, { count: number }> }>(request, "audit", "/api/dashboard/");
  const tile = ["responses_to_review", "plans_to_review", "verifications_pending", "closure_reviews"].reduce(
    (sum, key) => sum + dash.action_center[key].count, 0
  );
  expect(nav.recommendations).toBe(tile);
  const { body: list } = await apiGet<{ count: number }>(request, "audit", "/api/recommendations/?my_turn=true");
  expect(list.count).toBe(tile);
});

test("D36 team progress: one denominator, rounded to nearest", async ({ page, request }) => {
  const { body } = await apiGet<{ employees: { open: number; completed: number; assigned: number; completion_rate: number }[] }>(
    request, "head", "/api/team/workload/"
  );
  for (const row of body.employees) {
    expect(row.assigned).toBe(row.completed + row.open);
    const exact = row.assigned ? (row.completed * 100) / row.assigned : 0;
    expect(Math.abs(row.completion_rate - exact)).toBeLessThanOrEqual(row.open ? 1 : 0.5);
  }
  await signIn(page, request, "head");
  await page.goto("/department/team-progress");
  const assigned = page.getByTestId("team-assigned");
  await expect(assigned.first()).toBeVisible();
  const shown = (await assigned.allTextContents()).map(Number).sort();
  expect(shown).toEqual(body.employees.map((row) => row.assigned).sort());
});
