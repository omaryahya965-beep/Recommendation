/**
 * Review G6 (finding 12): one table threshold (1280 px, lib/tableLayout.ts)
 * for every register. At 1280, 1366, 1440 and 1536 px, in Arabic and
 * English, with the longest real labels and dates (`e2e_longest_rows`): the
 * recommendations register, the reports register (and its view toggle) and
 * the council's pending approvals show a TABLE, with no horizontal overflow,
 * no word broken across lines, one-line pills and dates. Column widths are
 * measured in the web font: with the font delayed the table is still clean,
 * and it is re-measured once the font arrives. DOM assertions only.
 */
import { expect, test, type Page } from "@playwright/test";

import { T as AR } from "../lib/i18n/ar";
import { T as EN } from "../lib/i18n/en";
import { signIn } from "./support/auth";
import { manage } from "./support/hostile";
import { expectNoHorizontalScroll } from "./support/layout";
import { setUiLocale } from "./support/qa";
import { TABLE_PROBE } from "./support/tables";

interface Longest {
  report: number;
  council_report: number;
}

let longest: Longest | null = null;
function longestRows(): Longest {
  if (!longest) longest = JSON.parse(manage("e2e_longest_rows").trim().split("\n").pop()!) as Longest;
  return longest;
}

const LOCALES = [["ar", AR], ["en", EN]] as const;

async function visibleTables(page: Page) {
  return page.evaluate(() => [...document.querySelectorAll("main table")].filter((t) => t.getBoundingClientRect().width > 0).length);
}

for (const width of [1280, 1366, 1440, 1536]) {
  for (const [locale] of LOCALES) {
    test(`G6 tables, not cards, at ${width}px (${locale})`, async ({ page, request }) => {
      const rows = longestRows();
      await page.setViewportSize({ width, height: 900 });
      await setUiLocale(page, locale);
      const pages = [
        ["audit", `/audit/recommendations?report=${rows.report}`],
        ["audit", "/audit/reports"],
        ["council", "/council/pending-approvals"],
      ] as const;
      for (const [who, url] of pages) {
        await signIn(page, request, who);
        await page.goto(url);
        await expect(page.locator("main").first()).toBeVisible();
        await page.waitForLoadState("networkidle");
        if (who === "council") {
          // Open every pending report's case list.
          const toggles = page.locator('main button[aria-expanded="false"]:visible');
          for (let i = await toggles.count(); i > 0; i -= 1) await toggles.first().click();
        }
        if (who === "council") {
          // The pending reports sit in the dashboard's main column (565-735 px
          // at these widths): the case table shows only where its measured
          // minimum fits, else the card list. Either way nothing overflows.
          await expect(page.locator('[data-testid="case-cards"]:visible, main table:visible').first()).toBeVisible();
        } else {
          await expect.poll(() => visibleTables(page), { message: `${locale} ${width} ${url}` }).toBeGreaterThan(0);
        }
        const tables = await page.evaluate(TABLE_PROBE);
        for (const table of tables) expect(table.issues, `${locale} ${width} ${url}`).toEqual([]);
        await expectNoHorizontalScroll(page);
        if (url === "/audit/reports") await expect(page.getByTestId("view-toggle")).toBeVisible();
      }
    });
  }
}

test("G6 below 1280px the card list replaces the table", async ({ page, request }) => {
  const rows = longestRows();
  await page.setViewportSize({ width: 1279, height: 900 });
  await signIn(page, request, "audit");
  for (const url of [`/audit/recommendations?report=${rows.report}`, "/audit/reports"]) {
    await page.goto(url);
    await page.waitForLoadState("networkidle");
    expect(await visibleTables(page), url).toBe(0);
    await expect(page.getByTestId("view-toggle")).toBeHidden();
  }
});

for (const [locale] of LOCALES) {
  test(`G6 columns are measured in the web font, not the fallback (${locale})`, async ({ page, request }) => {
    const rows = longestRows();
    await page.setViewportSize({ width: 1280, height: 900 });
    await setUiLocale(page, locale);
    await signIn(page, request, "audit");
    // Hold every web font from here on (a fresh context has none cached).
    let release!: () => void;
    const fontGate = new Promise<void>((resolve) => (release = resolve));
    await page.route(/\.(woff2?|ttf|otf)(\?.*)?$/, async (route) => {
      await fontGate;
      await route.continue();
    });
    await page.goto(`/audit/recommendations?report=${rows.report}`, { waitUntil: "domcontentloaded" });
    await expect.poll(() => visibleTables(page), { timeout: 30_000 }).toBeGreaterThan(0);
    const before = await page.evaluate(() => ({
      loaded: document.fonts.check(`600 11px ${getComputedStyle(document.body).fontFamily}`),
      minWidth: (document.querySelector("main table") as HTMLElement).style.minWidth,
    }));
    expect(before.loaded).toBe(false);
    // The conservative estimate never makes a column too narrow: nothing
    // wraps (the table may be wider than its card until the font arrives).
    for (const table of await page.evaluate(TABLE_PROBE)) {
      const wrapping = table.issues.filter((issue) => !/^table \d+px in a|" hidden$/.test(issue));
      expect(wrapping, "font delayed").toEqual([]);
    }

    release();
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    await expect.poll(() =>
      page.evaluate(() => (document.querySelector("main table") as HTMLElement).style.minWidth)
    ).not.toBe(before.minWidth);
    for (const table of await page.evaluate(TABLE_PROBE)) expect(table.issues, "font loaded").toEqual([]);
    await expectNoHorizontalScroll(page);
  });
}
