/**
 * What the global search box was given: a case reference (REC-0008, REC-8,
 * or a bare number), a report reference (RPT-0005), or words to match.
 */
export type SearchQuery =
  | { kind: "case"; id: number }
  | { kind: "report"; id: number }
  | { kind: "text"; text: string };

export function parseSearch(raw: string): SearchQuery {
  const text = raw.trim();
  const report = /^RPT-?0*(\d+)$/i.exec(text);
  if (report) return { kind: "report", id: Number(report[1]) };
  const rec = /^(?:REC-?)?0*(\d+)$/i.exec(text);
  if (rec) return { kind: "case", id: Number(rec[1]) };
  return { kind: "text", text };
}

/** The recommendation list request for a report reference or words. */
export function searchListUrl(query: Exclude<SearchQuery, { kind: "case" }>, pageSize = 8): string {
  return query.kind === "report"
    ? `/api/recommendations/?report=${query.id}&page_size=${pageSize}`
    : `/api/recommendations/?search=${encodeURIComponent(query.text)}&page_size=${pageSize}`;
}

/**
 * The one matching rule for list searches (D20), the same as the API's
 * ReferenceSearchFilter: RPT-n is that report only, REC-n that case only, a
 * bare number that record's number only (never "5" inside "0045"); words
 * match partially in any of `texts`.
 */
export function matchesQuery(raw: string, record: { kind: "case" | "report"; id: number }, texts: string[]): boolean {
  const text = raw.trim();
  if (!text) return true;
  const report = /^RPT-?0*(\d+)$/i.exec(text);
  if (report) return record.kind === "report" && record.id === Number(report[1]);
  const rec = /^REC-?0*(\d+)$/i.exec(text);
  if (rec) return record.kind === "case" && record.id === Number(rec[1]);
  const bare = /^0*(\d+)$/.exec(text);
  if (bare) return record.id === Number(bare[1]);
  const words = text.toLowerCase();
  return texts.some((value) => value.toLowerCase().includes(words));
}
