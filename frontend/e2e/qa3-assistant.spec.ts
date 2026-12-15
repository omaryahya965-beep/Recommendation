/**
 * QA round 3, D17/D18 in the browser: the assistant answers counts and lists
 * from the server in the UI language, shows its disclaimer once, never shows
 * the provider or a raw status code, and refuses out-of-scope questions.
 */
import { expect, test, type Page } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { apiGet } from "./support/api";
import { signIn } from "./support/auth";
import { setUiLocale } from "./support/qa";

const RAW = /\b[a-z]+(?:_[a-z]+)+\b/;

async function ask(page: Page, placeholder: string, label: string, question: string) {
  const before = await page.locator('[class*="bg-ai-light/50"]').count();
  await page.getByPlaceholder(placeholder).fill(question);
  await page.getByRole("button", { name: label }).click();
  await expect(page.locator('[class*="bg-ai-light/50"]')).toHaveCount(before + 1, { timeout: 30_000 });
  return page.locator('[class*="bg-ai-light/50"]').last();
}

test("D18 English UI: server answer in English, one disclaimer, no provider, no raw codes", async ({ page, request }) => {
  const { body } = await apiGet<{ count: number }>(request, "audit", "/api/recommendations/?overdue=true&issued=true");
  await setUiLocale(page, "en");
  await signIn(page, request, "audit");
  await page.goto("/audit/assistant");
  const bubble = await ask(page, EN.ai.askPlaceholder, EN.ai.ask, "ما التوصيات المتأخرة؟");
  await expect(bubble).toContainText(`Overdue recommendations (department delay): ${body.count}`);
  const second = await ask(page, EN.ai.askPlaceholder, EN.ai.ask, "Which recommendations are awaiting a response?");
  await expect(second).toContainText("Recommendations awaiting the department's response");
  await expect(page.getByTestId("assistant-disclaimer")).toHaveCount(1);
  const text = await page.locator("main").innerText();
  expect(text).not.toMatch(/openai|gpt-|anthropic/i);
  expect(text).not.toContain("This is advisory and does not change workflow status.");
  for (const content of await page.locator('[class*="bg-ai-light/50"]').allInnerTexts()) expect(content).not.toMatch(RAW);
});

test("D17 Arabic UI: another department is refused in Arabic", async ({ page, request }) => {
  await setUiLocale(page, "ar");
  await signIn(page, request, "head");
  await page.goto("/department/assistant");
  const bubble = await ask(page, AR.ai.askPlaceholder, AR.ai.ask, "ما التوصيات المفتوحة في دائرة الهندسة؟");
  await expect(bubble).toContainText("خارج صلاحياتك");
  await expect(bubble).not.toContainText("لا توجد");
  await expect(page.getByTestId("assistant-disclaimer")).toHaveCount(1);
});
