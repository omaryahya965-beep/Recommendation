/**
 * QA round 3, D22: a file that is gone shows a translated "file unavailable"
 * message inside the app, never the storage's raw error page.
 * (Legacy public vs private Cloudinary assets are covered with a mocked
 * client in apps.core.test_media_legacy; this stack stores files locally.)
 */
import fs from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { apiGet } from "./support/api";
import { signIn } from "./support/auth";
import { caseAwaitingVerification, setUiLocale } from "./support/qa";
import { openCase, openSection } from "./support/workspace";

const MEDIA = path.resolve(__dirname, "../../backend/.e2e-media");

function removeStored(fileName: string) {
  const stack = [MEDIA];
  while (stack.length) {
    const dir = stack.pop()!;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else if (entry.name === fileName) {
        fs.rmSync(full);
        return true;
      }
    }
  }
  return false;
}

for (const [locale, T] of [["ar", AR], ["en", EN]] as const) {
  test(`D22 a missing file says so in the app (${locale})`, async ({ page, request }) => {
    const id = await caseAwaitingVerification(request);
    const { body } = await apiGet<{ evidence_files: { file: string }[] }>(request, "audit", `/api/recommendations/${id}/`);
    const stored = body.evidence_files[0].file;
    expect(removeStored(stored)).toBe(true);

    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    await openCase(page, "audit", id);
    await openSection(page, "evidence");
    const item = page.getByTestId("evidence-item").filter({ visible: true }).first();
    await item.getByRole("button", { name: T.evidence.download }).click();
    const expected = T.apiErrors.codes.file_unavailable.replace("{name}", stored);
    await expect(page.getByRole("alert").filter({ hasText: expected }).first()).toBeVisible();
    expect(page.url()).not.toContain("cloudinary");
  });
}
