import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { recordCode } from "@/lib/format";
import { headerMinPx, useFontsReady } from "@/lib/tableMetrics";

/**
 * A register table. With `widths` (one width per header: px as a number, or a
 * CSS length; leave the flexible column `undefined`) it uses a fixed layout:
 * column widths come from the <colgroup>, never from the longest text in some
 * row (round 2). QA round 3 (D4/D9): each column is at least as wide as the
 * longest word of its header, so headers never break inside a word; callers
 * size status and date columns from the longest label and date of the current
 * language (lib/tableMetrics.ts); every row has the same height. The table's
 * minimum width is the sum of its columns; below it the table scrolls inside
 * its own card, never the page (callers switch to a card list first).
 */
const REM = 16;

function lengthPx(value: string | number | undefined): number {
  if (value === undefined) return 0;
  if (typeof value === "number") return value;
  const number = parseFloat(value);
  if (Number.isNaN(number)) return 0;
  return value.trim().endsWith("rem") ? number * REM : number;
}

/** Final px widths of a table's columns (undefined = the flexible one). */
export function ledgerColumns(headers: string[], widths: Array<string | number | undefined>, flexMinPx = 200) {
  const columns = headers.map((header, index) => {
    const given = widths[index];
    const floor = headerMinPx(header);
    return given === undefined ? undefined : Math.max(lengthPx(given), floor);
  });
  const flexFloor = Math.max(
    flexMinPx,
    ...headers.map((header, index) => (widths[index] === undefined ? headerMinPx(header) : 0))
  );
  const minWidth = columns.reduce<number>((sum, width) => sum + (width ?? flexFloor), 0);
  return { columns, minWidth };
}

export function LedgerTable({
  headers,
  widths,
  minWidth,
  flexMinPx,
  children,
  empty,
  framed = true,
}: {
  headers: string[];
  widths?: Array<string | number | undefined>;
  /** Overrides the computed minimum (the sum of the columns). */
  minWidth?: string;
  /** Narrowest the flexible column may get (px). */
  flexMinPx?: number;
  children: ReactNode;
  empty?: string;
  framed?: boolean;
}) {
  useFontsReady(); // G6: measure columns in the web font, not the fallback
  const hasRows = Array.isArray(children) ? children.length > 0 : Boolean(children);
  const layout = widths ? ledgerColumns(headers, widths, flexMinPx) : null;
  return (
    <div className={cn("scrollbar-thin overflow-x-auto bg-surface", framed && "rounded-xl border border-line shadow-sm")}>
      <table
        className={cn("w-full text-[13.5px]", layout && "table-fixed [&>tbody>tr]:h-[4.75rem]")}
        style={{ minWidth: minWidth ?? (layout ? `${layout.minWidth}px` : "760px") }}
        data-uniform-rows={layout ? "true" : undefined}
      >
        {layout ? (
          <colgroup>
            {layout.columns.map((width, index) => (
              <col key={index} style={width ? { width: `${width}px` } : undefined} />
            ))}
          </colgroup>
        ) : null}
        <thead className="sticky top-0 z-10">
          <tr className="bg-subtle/95 backdrop-blur-sm border-b border-line text-start text-[11.5px] font-bold uppercase tracking-wider text-ink-soft shadow-sm">
            {headers.map((h) => (
              // Breaks only between words (D9: never "RECOMMENDA-TION").
              <th key={h} className="px-3 py-3 text-start align-bottom break-normal [hyphens:none]">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {children}
        </tbody>
      </table>
      {!hasRows && empty ? (
        <div className="flex flex-col items-center justify-center py-12 px-4">
          <p className="text-[14px] text-ink-soft font-medium">{empty}</p>
        </div>
      ) : null}
    </div>
  );
}

/**
 * Text in a table cell: one line with an ellipsis (`lines={1}`) or at most two
 * (`lines={2}`), breaking even unbroken strings; the full text on hover.
 */
export function CellText({
  text,
  lines = 1,
  className,
  children,
}: {
  text: string;
  lines?: 1 | 2;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <span
      title={text}
      className={cn(
        "block min-w-0 break-words",
        lines === 1 ? "truncate" : "line-clamp-2",
        className
      )}
    >
      {children ?? <bdi>{text}</bdi>}
    </span>
  );
}

export function LedgerCell({
  children,
  mono,
  className = "",
}: {
  children: ReactNode;
  mono?: boolean;
  className?: string;
}) {
  return (
    <td className={cn("min-w-0 px-3 py-3 align-middle break-words group-hover:bg-subtle/30 transition-colors", mono && "font-mono text-[12.5px]", className)}>
      {children}
    </td>
  );
}

export function RecordId({ id, prefix = "REC" }: { id: number; prefix?: string }) {
  return (
    <span className="font-mono text-[12.5px] font-bold whitespace-nowrap text-primary-dark tracking-wide bg-primary-light px-1.5 py-0.5 rounded" dir="ltr">
      {recordCode(id, prefix)}
    </span>
  );
}
