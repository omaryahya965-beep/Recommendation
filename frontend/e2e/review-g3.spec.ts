/**
 * Review G3, finding 5: a page loaded before the criteria rule sends a
 * verification without `criteria`. The server refuses it with a specific
 * code and the page offers a Reload button. Simulated by removing the key
 * from the outgoing request. DOM and API assertions only.
 */
import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { apiGet } from "./support/api";
import { signIn } from "./support/auth";
import { answerAllCriteria, caseAwaitingVerification, setUiLocale } from "./support/qa";
import { openCase } from "./support/workspace";

for (const [locale, T] of [["ar", AR], ["en", EN]] as const) {
  test(`G3 an out-of-date page is told to reload (${locale})`, async ({ page, request }) => {
    const id = await caseAwaitingVerification(request);
    await page.route(`**/api/recommendations/${id}/verify/`, async (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}");
      delete body.criteria;
      await route.continue({ postData: JSON.stringify(body) });
    });
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await openCase(page, "audit", id);
    await expect(page.getByRole("group", { name: T.checklist.sustained })).toBeVisible();
    await answerAllCriteria(page, T.checklist.yes);
    await page.getByRole("button", { name: T.verify.submitAndSend, exact: true }).click();
    await page.getByRole("alertdialog").getByRole("button").last().click();
    const alert = page.getByRole("alert").filter({ hasText: T.apiErrors.codes.client_out_of_date });
    await expect(alert).toBeVisible();
    await expect(alert.getByTestId("reload-page")).toHaveText(T.common.reloadPage);
    const { body } = await apiGet<{ status: string }>(request, "audit", `/api/recommendations/${id}/`);
    expect(body.status).toBe("submitted_for_verification");
  });
}
