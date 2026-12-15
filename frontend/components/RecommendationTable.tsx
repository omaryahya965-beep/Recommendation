"use client";

import Link from "next/link";

import { CaseDue } from "@/components/home/Queues";
import { MobileRecordCard } from "@/components/mobile/MobileRecordCard";
import { CellText, LedgerCell, LedgerTable, RecordId, ledgerColumns } from "@/components/ui/Ledger";
import { RiskBadge } from "@/components/ui/RiskBadge";
import { StatusBadge } from "@/components/ui/StampBadge";
import { clipTitle } from "@/lib/finding";
import { formatTableDate } from "@/lib/format";
import { RISK_LABELS, T, useI18n } from "@/lib/i18n";
import type { RecommendationListItem } from "@/lib/types";
import { STATUS_NEXT_ACTION } from "@/lib/workflow";
import { dateColumnPx, recordColumnPx, riskColumnPx, statusColumnPx, useFontsReady } from "@/lib/tableMetrics";
import { CARDS_BELOW_TABLE, TABLE_VIEW, useFitsWidth } from "@/lib/tableLayout";

/** The same badge in the card and the table (review G6): only a recurrence
 * that audit has not confirmed yet is flagged. */
export function showsRecurrenceBadge(item: Pick<RecommendationListItem, "is_recurring" | "recurrence_confirmed">) {
  return Boolean(item.is_recurring && !item.recurrence_confirmed);
}

function RecurrenceBadge() {
  return (
    <span className="inline-flex rounded-md bg-ai-light px-1.5 py-0.5 text-[10px] font-medium text-ai-dark" data-testid="recurrence-badge">
      {T.common.recurringBadge}
    </span>
  );
}

export function RecommendationTable({
  items,
  detailHref,
  showDepartment = true,
}: {
  items: RecommendationListItem[];
  detailHref: (item: RecommendationListItem) => string;
  showDepartment?: boolean;
}) {
  useFontsReady(); // G6: measure columns in the web font, not the fallback
  useI18n();
  const headers = [
    T.table.number,
    T.table.recommendation,
    ...(showDepartment ? [T.common.department] : []),
    T.common.risk,
    T.common.status,
    // The server's binding deadline and its owner rule (W1/W2), as in the
    // register: a case waiting on audit or the council is never shown late.
    T.workflow.bindingDeadline,
  ];

  const widths = [
    recordColumnPx(),
    undefined,
    ...(showDepartment ? ["7.5rem"] : []),
    riskColumnPx(Object.values(RISK_LABELS)),
    statusColumnPx(),
    Math.max(dateColumnPx(), 120),
  ];
  // G6: this table is embedded in columns of different widths (the council's
  // pending reports, the AI insights), so it shows when its measured minimum
  // width fits the space it has; before that is known, from 1280 px.
  const { ref, fits } = useFitsWidth<HTMLDivElement>(ledgerColumns(headers, widths).minWidth);
  const cardsClass = fits === null ? CARDS_BELOW_TABLE : fits ? "hidden" : "";
  const tableClass = fits === null ? TABLE_VIEW : fits ? "" : "hidden";

  return (
    <div ref={ref} className="min-w-0">
      {/* G6: the responsible employee is the title's second line, so the
          table fits the 1280 px content width in both languages (the same
          columns as the register); below 1280 px, the card list. */}
      <ul className={`space-y-3 ${cardsClass}`} data-testid="case-cards">
        {items.map((item) => (
          <li key={item.id}>
            <MobileRecordCard
              href={detailHref(item)}
              id={item.id}
              title={clipTitle(item.title, 120)}
              status={item.status}
              risk={item.risk_level}
              owner={item.responsible_employee}
              department={showDepartment ? item.department_name : null}
              dueDate={item.deadline ?? null}
              dueLabel={item.deadline_source ? T.workflow.deadlineSource[item.deadline_source] : T.workflow.bindingDeadline}
              dueBadge={<CaseDue item={item} />}
              overdue={item.overdue}
              actionLabel={STATUS_NEXT_ACTION[item.status]?.action ?? T.table.view}
              badges={showsRecurrenceBadge(item) ? <RecurrenceBadge /> : null}
            />
          </li>
        ))}
      </ul>
      <div className={tableClass}>
        <LedgerTable
          headers={headers}
          widths={widths}
          empty={T.common.noResults}
        >
          {items.map((item) => (
            <tr key={item.id} className="hover:bg-primary-light/60">
              <LedgerCell mono>
                <Link href={detailHref(item)} className="hover:underline">
                  <RecordId id={item.id} />
                </Link>
              </LedgerCell>
              <LedgerCell>
                <Link href={detailHref(item)} className="block min-w-0 hover:text-primary-dark hover:underline">
                  <CellText text={item.title} />
                </Link>
                {item.responsible_employee ? (
                  <CellText
                    text={`${T.common.responsible}: ${item.responsible_employee}`}
                    className="mt-0.5 text-[11.5px] text-ink-soft"
                  />
                ) : null}
                {showsRecurrenceBadge(item) ? (
                  <span className="mt-1 block">
                    <RecurrenceBadge />
                  </span>
                ) : null}
              </LedgerCell>
              {showDepartment ? (
                <LedgerCell>
                  <CellText text={item.department_name} lines={2} />
                </LedgerCell>
              ) : null}
              <LedgerCell>
                <RiskBadge level={item.risk_level} />
              </LedgerCell>
              <LedgerCell>
                <StatusBadge status={item.status} fit />
              </LedgerCell>
              <LedgerCell mono>
                {item.deadline ? (
                  <span className="flex flex-col items-start gap-1">
                    <time className="whitespace-nowrap" dir="ltr">{formatTableDate(item.deadline)}</time>
                    <CaseDue item={item} />
                  </span>
                ) : (
                  <span className="text-muted">—</span>
                )}
              </LedgerCell>
            </tr>
          ))}
        </LedgerTable>
      </div>
    </div>
  );
}
