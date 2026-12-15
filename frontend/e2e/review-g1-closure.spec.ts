/**
 * Review finding 1 (G1): a "Sufficient" decision with a "No" answer used to
 * leave the case in closure review with a referral that could never pass.
 * The whole path, through the API and the UI: Sufficient with a "No" is
 * refused (server and screen), and a case in closure review can always be
 * returned to verification with a reason. DOM and API assertions only.
 */
import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { apiGet, apiPost } from "./support/api";
import { signIn } from "./support/auth";
import { ALL_CRITERIA_YES, answerAllCriteria, caseAwaitingVerification, setUiLocale } from "./support/qa";
import { actionPanel, openCase } from "./support/workspace";

const LOCALES = [["ar", AR], ["en", EN]] as const;

for (const [locale, T] of LOCALES) {
  test(`G1 Sufficient with a No is refused, closure review always has an exit (${locale})`, async ({ page, request }) => {
    const id = await caseAwaitingVerification(request);

    // API: Sufficient with a "No" is refused and names the criterion.
    const refused = await apiPost<{ code: string; params: { criteria: string[] } }>(
      request, "audit", `/api/recommendations/${id}/verify/`,
      { decision: "sufficient", criteria: { ...ALL_CRITERIA_YES, sustained: "no" } },
    );
    expect(refused.status).toBe(409);
    expect(refused.body.code).toBe("sufficient_criteria_not_met");
    expect(refused.body.params.criteria).toEqual(["sustained"]);
    expect((await apiGet<{ status: string }>(request, "audit", `/api/recommendations/${id}/`)).body.status)
      .toBe("submitted_for_verification");

    // UI: the Sufficient option is disabled and the reason is shown.
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await openCase(page, "audit", id);
    await answerAllCriteria(page, T.checklist.yes);
    await page.getByRole("group", { name: T.checklist.sustained }).getByRole("button", { name: T.checklist.no, exact: true }).click();
    await expect(page.getByTestId("criteria-unanswered")).toContainText(T.checklist.sustained);
    await expect(page.getByRole("button", { name: T.verify.submit, exact: true })).toBeDisabled();
    await page.getByRole("radio", { name: new RegExp(T.verify.partial) }).check();
    await expect(page.locator('input[name="verification-decision"][value="sufficient"]')).toBeDisabled();

    // A case in closure review (all Yes, no referral) can go back to verification.
    const sufficient = await apiPost(request, "audit", `/api/recommendations/${id}/verify/`, {
      decision: "sufficient", criteria: ALL_CRITERIA_YES,
    });
    expect(sufficient.status).toBe(200);
    await page.reload();
    const valve = actionPanel(page).getByTestId("return-to-verification");
    await valve.getByRole("button", { name: T.verify.returnToVerification }).click();
    await expect(valve.getByRole("alert")).toHaveText(T.apiErrors.codes.return_notes_required);
    await valve.locator('textarea[name="return_reason"]').fill("Recheck sustainment");
    await valve.getByRole("button", { name: T.verify.returnToVerification }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: T.verify.returnToVerification }).click();
    await expect.poll(async () =>
      (await apiGet<{ status: string }>(request, "audit", `/api/recommendations/${id}/`)).body.status,
    ).toBe("submitted_for_verification");
  });
}
