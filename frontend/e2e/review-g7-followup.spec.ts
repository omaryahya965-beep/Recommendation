/**
 * Review G7 (finding 8): follow-up rows rebuilt from incomplete history are
 * marked "Reconstructed" (with the reasons) and counted in a footnote, in
 * both languages. The `e2e_longest_rows` cases are inserted without any
 * audit trail, like imported legacy data. DOM assertions only.
 */
import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { signIn } from "./support/auth";
import { manage } from "./support/hostile";
import { isoFromToday, setUiLocale } from "./support/qa";

for (const [locale, T] of [["ar", AR], ["en", EN]] as const) {
  test(`G7 reconstructed rows are marked in the follow-up report (${locale})`, async ({ page, request }) => {
    manage("e2e_longest_rows");
    await page.setViewportSize({ width: 1440, height: 900 });
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await page.goto("/audit/followup-reports");
    await page.getByLabel(T.followup.from).fill(isoFromToday(-30));
    await page.getByLabel(T.followup.to).fill(isoFromToday(0));
    await page.getByRole("button", { name: T.followup.generateAction }).click();
    const report = page.getByTestId("followup-report").first();
    await expect(report).toBeVisible();
    const badge = report.locator('[data-testid="reconstructed-badge"]:visible').first();
    await expect(badge).toHaveText(T.followup.reconstructed);
    await expect(badge).toHaveAttribute("title", new RegExp(T.followup.reconstructedReasons.no_history));
    await expect(report.getByTestId("footnote-reconstructed")).toBeVisible();
  });
}
