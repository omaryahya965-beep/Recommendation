import { describe, expect, it } from "vitest";

import { matchesQuery, parseSearch, searchListUrl } from "./searchQuery";

describe("parseSearch", () => {
  it("reads case references in every written form", () => {
    for (const q of ["REC-0008", "rec-8", "REC8", "8", " 0008 "]) expect(parseSearch(q)).toEqual({ kind: "case", id: 8 });
  });

  it("reads report references", () => {
    for (const q of ["RPT-0005", "rpt-5", "RPT5"]) expect(parseSearch(q)).toEqual({ kind: "report", id: 5 });
  });

  it("keeps everything else as words", () => {
    expect(parseSearch("تقرير المالية")).toEqual({ kind: "text", text: "تقرير المالية" });
    expect(parseSearch("REC-8 cash")).toEqual({ kind: "text", text: "REC-8 cash" });
  });

  it("asks for a report's cases, or for matching words", () => {
    expect(searchListUrl({ kind: "report", id: 5 })).toBe("/api/recommendations/?report=5&page_size=8");
    expect(searchListUrl({ kind: "text", text: "ضبط السلف" })).toBe(
      `/api/recommendations/?search=${encodeURIComponent("ضبط السلف")}&page_size=8`
    );
  });
});

describe("matchesQuery (D20)", () => {
  const report = (id: number) => ({ kind: "report" as const, id });
  it("RPT-5 is report 5 only", () => {
    for (const q of ["RPT-5", "rpt5", "RPT-0005"]) {
      expect(matchesQuery(q, report(5), ["Cash audit"])).toBe(true);
      expect(matchesQuery(q, report(45), ["Cash audit"])).toBe(false);
      expect(matchesQuery(q, report(35), ["Cash audit"])).toBe(false);
    }
  });
  it("a bare number is exact, words are partial", () => {
    expect(matchesQuery("5", report(5), [])).toBe(true);
    expect(matchesQuery("5", report(45), ["Report 5 of the year"])).toBe(false);
    expect(matchesQuery("cash", report(45), ["Cash audit"])).toBe(true);
    expect(matchesQuery("REC-5", report(5), [])).toBe(false);
  });
});
