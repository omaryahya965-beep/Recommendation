import { describe, expect, it } from "vitest";

import { headerMinPx } from "@/lib/tableMetrics";

import { ledgerColumns } from "./Ledger";

describe("ledgerColumns (D4/D9)", () => {
  it("never makes a column narrower than its header's longest word", () => {
    const headers = ["Recommendation number", "Recommendation", "Status"];
    const { columns } = ledgerColumns(headers, ["2rem", undefined, 40]);
    expect(columns[0]).toBe(headerMinPx("Recommendation number"));
    expect(columns[1]).toBeUndefined();
    expect(columns[2]).toBeGreaterThanOrEqual(headerMinPx("Status"));
  });

  it("keeps a wider requested width and sums the columns for the table minimum", () => {
    const { columns, minWidth } = ledgerColumns(["No.", "Title", "Date"], ["10rem", undefined, 130], 200);
    expect(columns).toEqual([160, undefined, 130]);
    expect(minWidth).toBe(160 + 200 + 130);
  });
});
