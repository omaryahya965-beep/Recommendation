"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Download, LayoutList, Rows3, Search, SlidersHorizontal, X, ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CaseDue } from "@/components/home/Queues";
import { Sheet } from "@/components/mobile/Sheet";
import { SavedViews, viewQuery } from "@/components/register/SavedViews";
import { Button, Select, TextInput } from "@/components/ui/Base";
import { EmptyState, TableSkeleton } from "@/components/ui/EmptyState";
import { CellText, LedgerCell, LedgerTable, RecordId } from "@/components/ui/Ledger";
import { ErrorBanner } from "@/components/ui/Base";
import { RiskBadge } from "@/components/ui/RiskBadge";
import { StatusBadge } from "@/components/ui/StampBadge";
import { api, ApiError, downloadFile, errorMessage, loadAuth } from "@/lib/api";
import { cn } from "@/lib/cn";
import { clipTitle } from "@/lib/finding";
import { dayCount, formatDate, formatTableDate, localISODate, plural } from "@/lib/format";
import { useDepartments, usePrefetchRecommendation } from "@/lib/hooks";
import { RISK_LABELS, STATUS_LABELS, T, useI18n } from "@/lib/i18n";
import { LIVE } from "@/lib/queryPolicy";
import { useIsPhone } from "@/lib/useMediaQuery";
import { CARDS_BELOW_TABLE, TABLE_TOGGLE, TABLE_VIEW } from "@/lib/tableLayout";
import type { Paginated, RecommendationListItem, RecommendationStatus } from "@/lib/types";
import {
  EMPLOYEE_WORK_STATUSES,
  localizedWorkflowStages,
  normalizeStageId,
  STATUS_NEXT_ACTION,
} from "@/lib/workflow";
import { statusesForStage } from "@/lib/contract";
import { activeQueue, queueFilterKeys, queueParamKeys, queueTitle } from "@/lib/registerQueues";
import { dateColumnPx, recordColumnPx, riskColumnPx, statusColumnPx, useFontsReady } from "@/lib/tableMetrics";

const PAGE_SIZE = 25;

/**
 * The register's sort options; the API (RecommendationOrderingFilter) does the
 * sorting, and a deterministic tie-break (-priority_score, -created_at, -id)
 * always follows. The first option is the default order and stays unchanged.
 */
function sortOptions() {
  return [
    // The 0-100 priority score Internal Audit sets on a case (default 0), highest
    // first; it is not the risk level, so the label names the score.
    { value: "-priority_score", label: T.register.sortPriority },
    { value: "-created_at", label: T.register.sortNewest },
    { value: "created_at", label: T.register.sortOldest },
    // Severity, highest first (by rank, not alphabetically), then the nearest
    // binding deadline; undated cases last within each risk.
    { value: "-risk_level,deadline", label: T.register.sortRisk },
    // The binding deadline (plan, audit-set after verification, or response).
    { value: "deadline", label: T.register.sortDeadline },
    { value: "waiting", label: T.register.sortWaiting },
    // Newest arrival in the current status first (the home queues' order).
    { value: "-waiting", label: T.queues.newestFirst },
    { value: "target_date", label: T.register.sortPlanDate },
  ] as const;
}

function assignedToMe(item: RecommendationListItem) {
  const auth = loadAuth();
  if (!auth) return false;
  const owner = (item.responsible_employee ?? "").trim();
  if (!owner) return true;
  const name = (auth.user.full_name_ar || "").trim();
  return owner === name || owner === auth.user.username;
}

/** Worth a chip: late, response late, or due within a week. */
function urgent(item: RecommendationListItem) {
  return item.overdue || item.response_overdue || (item.due_in_days != null && item.due_in_days <= 7);
}

/** "Internal Audit · 12 days in this queue" — who holds the case and for how long. */
function waitingText(item: RecommendationListItem) {
  const who = T.workflow.waitingOn[item.waiting_on];
  return item.days_waiting > 0
    ? `${who} · ${T.home.waitingDays.replace("{days}", dayCount(item.days_waiting))}`
    : `${who} · ${T.home.waitingToday}`;
}

const RISK_BORDER_TONES: Record<string, string> = {
  high: "border-s-danger",
  medium: "border-s-warning",
  low: "border-s-success",
};

type PrefetchHandlers = ReturnType<ReturnType<typeof usePrefetchRecommendation>>;

function RegisterCard({
  item,
  href,
  mine = false,
  hideDepartment = false,
  intent,
}: {
  item: RecommendationListItem;
  href: string;
  mine?: boolean;
  hideDepartment?: boolean;
  intent?: PrefetchHandlers;
}) {
  useI18n();
  const next = STATUS_NEXT_ACTION[item.status];
  const borderTone = RISK_BORDER_TONES[item.risk_level] || "border-s-line";

  return (
    <li {...intent}>
      <Link
        href={href}
        className={cn(
          "group block rounded-xl border border-line bg-surface p-5 transition-all duration-200 border-s-4",
          borderTone,
          "hover:border-primary/40 hover:shadow-md",
          item.overdue && "border-danger/30"
        )}
      >
        <div className="flex flex-col-reverse gap-2.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-3">
              <RecordId id={item.id} />
              {item.is_recurring ? (
                <span className="rounded-full bg-warning-light/50 px-2.5 py-0.5 text-[11px] font-bold text-warning-dark ring-1 ring-warning/30">
                  {item.recurrence_confirmed ? T.case.recurrenceConfirmed : T.common.recurringBadge}
                </span>
              ) : null}
            </div>
            <h2
              className="mt-3 line-clamp-3 font-heading text-[16px] font-semibold leading-snug text-navy [overflow-wrap:anywhere] group-hover:text-primary transition-colors"
              title={item.title}
            >
              <bdi>{clipTitle(item.title, 130)}</bdi>
            </h2>
            <p className="mt-1 line-clamp-2 text-[13px] text-ink-soft [overflow-wrap:anywhere]">
              {hideDepartment ? null : <>{item.department_name} • </>}<bdi>{item.report_title}</bdi>
            </p>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <StatusBadge status={item.status} />
            <RiskBadge level={item.risk_level} />
          </div>
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3 rounded-lg border-t border-line bg-subtle/30 p-3 pt-4 text-[13px] lg:grid-cols-4">
          {mine ? null : (
            <div>
              <dt className="text-muted font-semibold text-[11px] uppercase tracking-wider mb-0.5">{T.common.responsible}</dt>
              <dd className="truncate font-medium text-ink">{item.responsible_employee ?? T.common.none}</dd>
            </div>
          )}
          <div>
            <dt className="text-muted font-semibold text-[11px] uppercase tracking-wider mb-0.5">
              {item.deadline_source ? T.workflow.deadlineSource[item.deadline_source] : T.workflow.bindingDeadline}
            </dt>
            <dd className="flex min-w-0 flex-wrap items-center gap-2 font-medium text-ink">
              <span className="font-mono text-muted" dir="ltr">{formatDate(item.deadline)}</span>
              {urgent(item) ? <CaseDue item={item} /> : null}
            </dd>
          </div>
          <div>
            {/* D33: a score out of 100 set by Internal Audit, not a completion bar. */}
            <dt className="text-muted font-semibold text-[11px] uppercase tracking-wider mb-0.5">{T.common.auditPriorityScore}</dt>
            <dd className="font-mono font-bold text-ink" dir="ltr" data-testid="priority-score">
              {item.priority_score} / 100
            </dd>
          </div>
          <div className="min-w-0">
            <dt className="text-muted font-semibold text-[11px] uppercase tracking-wider mb-0.5">{T.workflow.requiredAction}</dt>
            <dd className="truncate font-bold text-primary-dark uppercase tracking-wide text-[12px]" title={next.action}>
              {next.action}
            </dd>
            {item.waiting_on !== "none" ? (
              <dd className="mt-0.5 truncate text-[11.5px] text-muted">{waitingText(item)}</dd>
            ) : null}
          </div>
        </dl>
      </Link>
    </li>
  );
}

function CompactTable({
  items,
  detailBase,
  hideDepartment = false,
  intentFor,
}: {
  items: RecommendationListItem[];
  detailBase: string;
  hideDepartment?: boolean;
  intentFor?: (id: number) => PrefetchHandlers;
}) {
  useFontsReady(); // G6: measure columns in the web font, not the fallback
  useI18n();
  return (
    <LedgerTable
      headers={[
        T.table.number,
        T.table.recommendation,
        ...(hideDepartment ? [] : [T.common.department]),
        T.common.status,
        T.common.risk,
        T.workflow.bindingDeadline,
      ]}
      // D4/D9: status and deadline columns fit the longest label and date of
      // the current language on one line; "waiting on" is the status's second
      // line; the title takes the rest. Fits 1280 px in both languages.
      widths={[
        recordColumnPx(),
        undefined,
        ...(hideDepartment ? [] : ["7.5rem"]),
        statusColumnPx(),
        riskColumnPx(Object.values(RISK_LABELS)),
        Math.max(dateColumnPx(), 120),
      ]}
    >
      {items.map((item) => (
        <tr key={item.id} className="group transition-colors hover:bg-subtle/60" {...intentFor?.(item.id)}>
          <LedgerCell mono>
            <Link href={`${detailBase}/${item.id}`} className="font-bold text-primary hover:text-primary-dark hover:underline">
              <RecordId id={item.id} />
            </Link>
          </LedgerCell>
          <LedgerCell>
            <Link href={`${detailBase}/${item.id}`} className="block min-w-0 font-medium text-ink group-hover:text-primary transition-colors">
              <CellText text={item.title} />
            </Link>
          </LedgerCell>
          {hideDepartment ? null : (
            <LedgerCell>
              <CellText text={item.department_name} lines={2} />
            </LedgerCell>
          )}
          <LedgerCell>
            <StatusBadge status={item.status} fit />
            {item.waiting_on === "none" ? null : (
              <CellText text={waitingText(item)} className="mt-1 text-[11.5px] text-ink-soft" />
            )}
          </LedgerCell>
          <LedgerCell>
            <RiskBadge level={item.risk_level} />
          </LedgerCell>
          <LedgerCell mono>
            <span className="flex flex-col items-start gap-1">
              <span className="whitespace-nowrap font-mono font-medium text-muted" dir="ltr">{formatTableDate(item.deadline)}</span>
              {urgent(item) ? <CaseDue item={item} /> : null}
            </span>
          </LedgerCell>
        </tr>
      ))}
    </LedgerTable>
  );
}

export function RecommendationRegister(props: {
  detailBase: string;
  showDepartmentFilter?: boolean;
  createHref?: string;
  mine?: boolean;
  departmentOnly?: boolean;
}) {
  useI18n();
  return (
    <Suspense fallback={<TableSkeleton />}>
      <RegisterInner {...props} />
    </Suspense>
  );
}

const WAITING_SIDES = ["department", "audit", "council"] as const;

/** Filters that arrive from dashboard links; the API evaluates them with the same rules as the badges. */
const LINK_FILTERS = [
  "status__in",
  "waiting_on",
  "waiting_over",
  "overdue_age",
  "my_turn",
  "response_overdue",
  "due_within",
  "report",
  "responsible_employee",
  "open",
  "issued",
  "recurrence_confirmed",
] as const;

/** A removable chip for each dashboard-link filter, so a filtered list says why. */
function linkFilterChips(searchParams: URLSearchParams): Array<{ key: string; label: string }> {
  const chips: Array<{ key: string; label: string }> = [];
  const value = (key: string) => searchParams.get(key);
  const statuses = value("status__in");
  if (statuses) {
    chips.push({
      key: "status__in",
      label: T.register.chipStatuses.replace(
        "{list}",
        statuses
          .split(",")
          .map((item) => STATUS_LABELS[item] ?? item)
          .join(T.register.listSeparator)
      ),
    });
  }
  const sides = value("waiting_on");
  if (sides) {
    const who = sides
      .split(",")
      .map((side) => T.workflow.waitingOn[side as keyof typeof T.workflow.waitingOn] ?? side)
      .join(T.register.listSeparator);
    chips.push({ key: "waiting_on", label: T.register.chipWaitingOn.replace("{who}", who) });
  }
  if (value("waiting_over")) {
    chips.push({ key: "waiting_over", label: T.register.chipWaitingOver.replace("{days}", value("waiting_over")!) });
  }
  const age = value("overdue_age");
  if (age) {
    const range = { "1-30": T.insights.aging1, "31-90": T.insights.aging2, "91+": T.insights.aging3 }[age] ?? age;
    chips.push({ key: "overdue_age", label: T.register.chipOverdueAge.replace("{range}", range) });
  }
  if (value("due_within")) {
    chips.push({ key: "due_within", label: T.register.chipDueWithin.replace("{days}", value("due_within")!) });
  }
  if (value("responsible_employee")) chips.push({ key: "responsible_employee", label: T.register.chipEmployee });
  if (value("open") === "true") chips.push({ key: "open", label: T.register.chipOpen });
  if (value("issued") === "true") chips.push({ key: "issued", label: T.register.chipIssued });
  if (value("my_turn") === "true") chips.push({ key: "my_turn", label: T.register.chipMyTurn });
  if (value("response_overdue") === "true") chips.push({ key: "response_overdue", label: T.register.chipResponseLate });
  if (value("report")) chips.push({ key: "report", label: T.register.chipReport });
  if (value("recurrence_confirmed") === "false") {
    chips.push({ key: "recurrence_confirmed", label: T.register.chipUnconfirmedRecurrence });
  }
  if (value("recurrence_confirmed") === "true") {
    chips.push({ key: "recurrence_confirmed", label: T.register.chipConfirmedRecurrence });
  }
  return chips;
}

function RegisterInner({
  detailBase,
  showDepartmentFilter = false,
  createHref,
  mine = false,
  departmentOnly = false,
}: {
  detailBase: string;
  showDepartmentFilter?: boolean;
  createHref?: string;
  mine?: boolean;
  departmentOnly?: boolean;
}) {
  const { locale } = useI18n();
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const [filtersOpen, setFiltersOpen] = useState(false);
  const phone = useIsPhone();
  const [view, setView] = useState<"list" | "compact">("compact");

  // Old nine-stage ids in saved links still resolve.
  const stage = normalizeStageId(searchParams.get("stage")) ?? "";
  const status = searchParams.get("status") ?? "";
  const risk = searchParams.get("risk_level") ?? "";
  const department = searchParams.get("report__department") ?? "";
  const search = searchParams.get("search") ?? "";
  const ordering = searchParams.get("ordering") ?? "-priority_score";
  // A whole page number from 1 up; "-1", "abc" or "2.5" in a link fall back (BUG-22).
  const rawPage = searchParams.get("page");
  const page = Math.max(1, Math.floor(Number(rawPage ?? "1")) || 1);
  const overdueOnly = searchParams.get("overdue") === "1";
  const recurringOnly = searchParams.get("is_recurring") === "true";
  const waitingOn = searchParams.get("waiting_on") ?? "";

  const [searchDraft, setSearchDraft] = useState(search);

  // Queries written with router.replace that the URL does not show yet. Two
  // filters changed in quick succession must compose: the second change
  // builds on the first, not on the stale URL (BUG-20).
  const pendingQueries = useRef<string[]>([]);
  const currentQuery = searchParams.toString();
  useEffect(() => {
    const index = pendingQueries.current.indexOf(currentQuery);
    // Our own write arrived: keep only the ones after it. Anything else
    // (back/forward, a link) replaces the URL, so drop them all.
    pendingQueries.current = index === -1 ? [] : pendingQueries.current.slice(index + 1);
  }, [currentQuery]);

  const setParams = useCallback(
    (patch: Record<string, string | null>) => {
      const pending = pendingQueries.current;
      const next = new URLSearchParams(pending.length ? pending[pending.length - 1] : searchParams.toString());
      for (const [key, value] of Object.entries(patch)) {
        if (!value) next.delete(key);
        else next.set(key, value);
      }
      if (!("page" in patch)) next.set("page", "1");
      const query = next.toString();
      pendingQueries.current = [...pending, query];
      router.replace(query ? `${pathname}?${query}` : pathname);
    },
    [searchParams, router, pathname]
  );

  useEffect(() => {
    const next = searchDraft.trim();
    if (next === search) return;
    const timer = window.setTimeout(() => {
      setParams({ search: next || null });
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchDraft, search, setParams]);

  const params = useMemo(() => {
    const query = new URLSearchParams();
    const allowed = new Set<RecommendationStatus>(EMPLOYEE_WORK_STATUSES);

    if (mine) {
      if (status && allowed.has(status as RecommendationStatus)) {
        query.set("status", status);
      } else if (stage) {
        const overlap = statusesForStage(stage).filter((item) => allowed.has(item));
        if (overlap.length) query.set("status__in", overlap.join(","));
        else query.set("status", "draft");
      } else {
        query.set("status__in", EMPLOYEE_WORK_STATUSES.join(","));
      }
    } else if (status) {
      query.set("status", status);
    } else if (stage) {
      query.set("stage", stage);
    }
    // Queue links from the dashboards (evaluated by the API, same rules as the badges).
    for (const key of LINK_FILTERS) {
      const value = searchParams.get(key);
      if (value) query.set(key, value);
    }
    if (risk) query.set("risk_level", risk);
    if (department && !mine && !departmentOnly) query.set("report__department", department);
    if (search) query.set("search", search);
    if (recurringOnly) query.set("is_recurring", "true");
    // Evaluated in SQL so the count and pagination are correct.
    if (overdueOnly) query.set("overdue", "true");
    query.set("ordering", ordering);
    query.set("page", String(page));
    return query;
  }, [mine, departmentOnly, stage, status, risk, department, search, recurringOnly, overdueOnly, ordering, page, searchParams]);

  const scopeKey = mine ? "mine" : departmentOnly ? "department" : "all";
  const { data, isLoading, isError, refetch, isPlaceholderData } = useQuery({
    queryKey: ["recommendations", scopeKey, params.toString()],
    queryFn: async (): Promise<Paginated<RecommendationListItem> & { clampedPage?: number }> => {
      try {
        return await api<Paginated<RecommendationListItem>>(`/api/recommendations/?${params}`);
      } catch (err) {
        // A page past the end (an old link, or rows that left the filter):
        // show the last page instead of a permanent error (BUG-22).
        if (!(err instanceof ApiError) || err.status !== 404 || page <= 1) throw err;
        const query = new URLSearchParams(params);
        query.set("page", "1");
        const first = await api<Paginated<RecommendationListItem>>(`/api/recommendations/?${query}`);
        const last = Math.max(1, Math.ceil(first.count / PAGE_SIZE));
        if (last === 1) return { ...first, clampedPage: 1 };
        query.set("page", String(last));
        return { ...(await api<Paginated<RecommendationListItem>>(`/api/recommendations/?${query}`)), clampedPage: last };
      }
    },
    ...LIVE,
    // Changing page or filter keeps the current rows on screen (dimmed)
    // instead of flashing a skeleton while the next page loads.
    placeholderData: keepPreviousData,
  });
  const intentFor = usePrefetchRecommendation();

  const { data: departments } = useDepartments();

  const hideDepartment = mine || departmentOnly;
  const myDepartment = loadAuth()?.user.department ?? null;
  const items = (data?.results ?? []).filter((item) => {
    if (mine && !assignedToMe(item)) return false;
    if (mine && !EMPLOYEE_WORK_STATUSES.includes(item.status)) return false;
    if (departmentOnly && myDepartment != null && item.department !== myDepartment) return false;
    return true;
  });
  const totalPages = data ? Math.max(1, Math.ceil(data.count / PAGE_SIZE)) : 1;

  // Keep the URL on the page actually shown.
  const shownPage = isPlaceholderData ? page : (data?.clampedPage ?? page);
  useEffect(() => {
    if (rawPage !== null && rawPage !== String(shownPage)) setParams({ page: String(shownPage) });
  }, [rawPage, shownPage, setParams]);

  const stages = localizedWorkflowStages().filter((item) =>
    mine ? item.statuses.some((statusId) => EMPLOYEE_WORK_STATUSES.includes(statusId)) : true
  );
  const statusOptions = Object.entries(STATUS_LABELS).filter(([value]) =>
    mine ? EMPLOYEE_WORK_STATUSES.includes(value as RecommendationStatus) : true
  );
  const chips = [
    stage ? { key: "stage", label: stages.find((item) => item.id === stage)?.label ?? stage } : null,
    status ? { key: "status", label: STATUS_LABELS[status] ?? status } : null,
    risk ? { key: "risk_level", label: RISK_LABELS[risk] ?? risk } : null,
    department && !departmentOnly
      ? {
          key: "report__department",
          label: departments?.results.find((item) => String(item.id) === department)?.name ?? department,
        }
      : null,
    search ? { key: "search", label: `"${search}"` } : null,
    overdueOnly ? { key: "overdue", label: T.filters.overdueOnly } : null,
    recurringOnly ? { key: "is_recurring", label: T.filters.recurringOnly } : null,
    ...linkFilterChips(searchParams),
  ].filter(Boolean) as Array<{ key: string; label: string }>;
  // Opened from a home queue: one chip names the queue instead of its parts.
  const queue = activeQueue(searchParams);
  if (queue) {
    const parts = new Set(queueFilterKeys(queue));
    chips.splice(0, chips.length, { key: "queue", label: T.queues.queueChip.replace("{name}", queueTitle(queue)) },
      ...chips.filter((chip) => !parts.has(chip.key)));
  }

  // Exports the complete filtered result set from the server (not just this page).
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const exportCsv = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const query = new URLSearchParams(params);
      query.delete("page");
      await downloadFile(
        `/api/recommendations/export/?${query.toString()}`,
        `recommendations-${localISODate()}.csv`
      );
    } catch (err) {
      setExportError(errorMessage(err));
    } finally {
      setExporting(false);
    }
  };

  const DirForward = locale === "ar" ? ChevronLeft : ChevronRight;
  const DirBack = locale === "ar" ? ChevronRight : ChevronLeft;

  // The same filter controls inline on desktop and in a sheet on phones.
  const filterSelects = (
    <>
    <label className="block text-sm">
      <span className="mb-2 block text-[13px] font-bold text-navy">{T.register.stage}</span>
      <Select value={stage} onChange={(event) => setParams({ stage: event.target.value || null, status: null })}>
        <option value="">{T.common.all}</option>
        {stages.map((item) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </Select>
    </label>

    <label className="block text-sm">
      <span className="mb-2 block text-[13px] font-bold text-navy">{T.common.status}</span>
      <Select value={status} onChange={(event) => setParams({ status: event.target.value || null, stage: null })}>
        <option value="">{T.common.all}</option>
        {statusOptions.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </Select>
    </label>

    <label className="block text-sm">
      <span className="mb-2 block text-[13px] font-bold text-navy">{T.common.risk}</span>
      <Select value={risk} onChange={(event) => setParams({ risk_level: event.target.value || null })}>
        <option value="">{T.common.all}</option>
        {Object.entries(RISK_LABELS).map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </Select>
    </label>

    <label className="block text-sm">
      <span className="mb-2 block text-[13px] font-bold text-navy">{T.register.waitingColumn}</span>
      <Select
        value={(WAITING_SIDES as readonly string[]).includes(waitingOn) ? waitingOn : ""}
        onChange={(event) => setParams({ waiting_on: event.target.value || null })}
      >
        <option value="">{T.common.all}</option>
        {WAITING_SIDES.map((side) => (
          <option key={side} value={side}>
            {T.workflow.waitingOn[side]}
          </option>
        ))}
      </Select>
    </label>

    {showDepartmentFilter && !mine && !departmentOnly ? (
      <label className="block text-sm">
        <span className="mb-2 block text-[13px] font-bold text-navy">{T.common.department}</span>
        <Select
          value={department}
          onChange={(event) => setParams({ report__department: event.target.value || null })}
        >
          <option value="">{T.common.all}</option>
          {departments?.results.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </Select>
      </label>
    ) : null}

    
    </>
  );
  const filterChecks = (
    <>
    <label className="flex min-h-11 items-center gap-2.5 text-[14px] font-bold text-navy cursor-pointer select-none">
      <input
        type="checkbox"
        name="overdue"
        checked={overdueOnly}
        onChange={(event) => setParams({ overdue: event.target.checked ? "1" : null })}
        className="size-4.5 rounded border-line text-primary focus:ring-primary accent-primary"
      />
      {T.filters.overdueOnly}
    </label>
    <label className="flex min-h-11 items-center gap-2.5 text-[14px] font-bold text-navy cursor-pointer select-none">
      <input
        type="checkbox"
        name="is_recurring"
        checked={recurringOnly}
        onChange={(event) => setParams({ is_recurring: event.target.checked ? "true" : null })}
        className="size-4.5 rounded border-line text-primary focus:ring-primary accent-primary"
      />
      {T.filters.recurringOnly}
    </label>
    <label className="flex min-h-11 items-center gap-2.5 text-[14px] font-bold text-navy cursor-pointer select-none">
      <input
        type="checkbox"
        name="my_turn"
        checked={searchParams.get("my_turn") === "true"}
        onChange={(event) => setParams({ my_turn: event.target.checked ? "true" : null })}
        className="size-4.5 rounded border-line text-primary focus:ring-primary accent-primary"
      />
      {T.register.chipMyTurn}
    </label>
    
    </>
  );
  const resetFilters = () => {
    setSearchDraft("");
    router.replace(pathname);
  };


  return (
    <div className="space-y-6">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface p-3 shadow-sm md:gap-3 md:p-4">
        <form
          className="flex min-w-0 flex-1 items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            setParams({ search: searchDraft || null });
          }}
        >
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute inset-y-0 start-3 my-auto size-4 text-muted" />
            <TextInput
              value={searchDraft}
              onChange={(event) => setSearchDraft(event.target.value)}
              placeholder={T.nav.searchPlaceholder}
              className="ps-9 bg-subtle/50 focus:bg-surface transition-all"
              aria-label={T.common.search}
            />
          </div>
        </form>

        <Button
          type="button"
          variant={filtersOpen || chips.length ? "secondary" : "ghost"}
          onClick={() => setFiltersOpen((value) => !value)}
          className="font-bold gap-2 max-md:size-12 max-md:p-0"
          aria-label={T.filters.title}
        >
          <SlidersHorizontal className="size-4" />
          <span className="max-md:sr-only">{T.filters.title}</span>
          {chips.length ? <span className="flex size-5 items-center justify-center rounded-full bg-primary/20 text-primary-dark text-[11px] font-bold font-mono">{chips.length}</span> : null}
        </Button>

        <Select
          value={ordering}
          onChange={(event) => setParams({ ordering: event.target.value })}
          className="w-auto font-medium max-md:hidden"
          aria-label={T.register.sortBy}
        >
          {sortOptions().map((sort) => (
            <option key={sort.value} value={sort.value}>
              {sort.label}
            </option>
          ))}
        </Select>

        {/* D32: the table exists from 1280 px (xl); below it the card list is the
            only view, so the toggle would do nothing and is not offered. */}
        <div className={cn("overflow-hidden rounded-lg border border-line shadow-sm", TABLE_TOGGLE)} data-testid="view-toggle">
          <button
            type="button"
            onClick={() => setView("list")}
            aria-pressed={view === "list"}
            aria-label={T.register.viewList}
            className={cn("p-2.5 transition-colors", view === "list" ? "bg-primary text-white" : "text-ink-soft hover:bg-subtle")}
          >
            <LayoutList className="size-4.5" />
          </button>
          <button
            type="button"
            onClick={() => setView("compact")}
            aria-pressed={view === "compact"}
            aria-label={T.register.viewCompact}
            className={cn("p-2.5 transition-colors", view === "compact" ? "bg-primary text-white" : "text-ink-soft hover:bg-subtle")}
          >
            <Rows3 className="size-4.5" />
          </button>
        </div>

        <Button
          type="button"
          variant="ghost"
          onClick={exportCsv}
          disabled={exporting || !data?.count}
          className="font-bold gap-1.5 max-md:size-12 max-md:p-0"
          aria-label={T.register.export}
        >
          <Download className="size-4" />
          <span className="max-md:sr-only">{T.register.export}</span>
        </Button>

        {createHref ? (
          <Link href={createHref} className="w-full md:w-auto">
            <Button className="min-h-12 w-full font-bold shadow-md md:w-auto">{T.register.new}</Button>
          </Link>
        ) : null}
      </div>

      {/* Filter panel: inline on desktop, a sheet on phones */}
      {phone ? (
        <Sheet
          open={filtersOpen}
          onClose={() => setFiltersOpen(false)}
          title={T.mobile.filters}
          size="full"
          testId="filter-sheet"
          footer={
            <div className="flex gap-2">
              <Button type="button" className="min-h-12 flex-1" onClick={() => setFiltersOpen(false)}>
                {plural(data?.count ?? 0, T.mobile.showResults)}
              </Button>
              <Button type="button" variant="ghost" className="min-h-12 ring-1 ring-line" onClick={resetFilters}>
                {T.filters.reset}
              </Button>
            </div>
          }
        >
          <div className="space-y-5">
            <label className="block text-sm">
              <span className="mb-2 block text-[13px] font-bold text-navy">{T.mobile.sortBy}</span>
              <Select value={ordering} onChange={(event) => setParams({ ordering: event.target.value })}>
                {sortOptions().map((sort) => (
                  <option key={sort.value} value={sort.value}>
                    {sort.label}
                  </option>
                ))}
              </Select>
            </label>
            {filterSelects}
            <div className="flex flex-col gap-1 border-t border-line/60 pt-3">{filterChecks}</div>
          </div>
        </Sheet>
      ) : filtersOpen ? (
        <div className="grid grid-cols-1 gap-5 rounded-xl border border-line bg-surface p-5 shadow-inner ring-1 ring-inset ring-line/50 md:grid-cols-2 lg:grid-cols-4 animate-scale-in">
          {filterSelects}
          <div className="flex flex-col gap-3 border-t border-line/60 pt-4 mt-1 md:col-span-2 md:flex-row md:flex-wrap md:items-center md:gap-6 lg:col-span-4">
            {filterChecks}
            <div className="flex w-full flex-col gap-2 md:ms-auto md:w-auto md:flex-row">
              <Button type="button" className="min-h-12 w-full md:w-auto" onClick={() => setFiltersOpen(false)}>
                {T.filters.apply}
              </Button>
              <Button type="button" variant="ghost" className="min-h-12 w-full md:w-auto" onClick={resetFilters}>
                {T.filters.reset}
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      {/* Active filters + result count */}
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium text-ink-soft">
          <span className="font-mono font-bold text-navy bg-subtle px-2 py-0.5 rounded border border-line" dir="ltr">
            {data?.count ?? 0}
          </span>{" "}
          {T.register.resultCount}
        </span>
        {chips.map((chip) => (
          <button
            key={chip.key}
            type="button"
            onClick={() => {
              if (chip.key === "search") setSearchDraft("");
              if (chip.key === "queue" && queue) {
                setParams(Object.fromEntries(queueParamKeys(queue).map((key) => [key, null])));
              } else {
                setParams({ [chip.key]: null });
              }
            }}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-full border border-primary/20 bg-primary-light/50 px-3 py-1 text-[13px] font-bold text-primary-dark"
          >
            {chip.label}
            <X className="size-3.5" />
          </button>
        ))}
        {chips.length ? (
          <button
            type="button"
            onClick={() => {
              setSearchDraft("");
              router.replace(pathname);
            }}
            className="min-h-11 text-[13px] font-bold text-primary-dark"
          >
            {T.register.clearFilters}
          </button>
        ) : null}
      </div>

      <SavedViews
        scope={pathname}
        currentQuery={viewQuery(searchParams)}
        canSave={chips.length > 0 || searchParams.has("ordering")}
        suggestedName={queue ? queueTitle(queue) : undefined}
        onApply={(query) => {
          setSearchDraft(new URLSearchParams(query).get("search") ?? "");
          router.replace(query ? `${pathname}?${query}` : pathname);
        }}
      />

      {exportError ? <ErrorBanner message={exportError} onRetry={() => void exportCsv()} /> : null}

      {/* Results */}
      {isLoading ? (
        <TableSkeleton />
      ) : isError ? (
        <ErrorBanner message={T.common.error} onRetry={() => refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={<Search className="size-8" />}
          title={chips.length ? T.empty.search : T.empty.generic}
          description={chips.length ? T.register.clearFilters : undefined}
          className="bg-surface py-16"
        />
      ) : (
        <>
          <div aria-busy={isPlaceholderData} className={cn("transition-opacity", isPlaceholderData && "opacity-60")}>
          <ul className={cn("space-y-3", view === "compact" && CARDS_BELOW_TABLE)}>
            {items.map((item) => (
              <RegisterCard
                key={item.id}
                item={item}
                href={`${detailBase}/${item.id}`}
                mine={mine}
                hideDepartment={hideDepartment}
                intent={intentFor(item.id)}
              />
            ))}
          </ul>
          {view === "compact" ? (
            <div className={TABLE_VIEW}>
              <CompactTable items={items} detailBase={detailBase} hideDepartment={hideDepartment} intentFor={intentFor} />
            </div>
          ) : null}
          </div>
        </>
      )}

      {totalPages > 1 ? (
        <nav className="flex items-center justify-center gap-4 pt-4" aria-label={T.common.page}>
          <Button variant="ghost" disabled={page <= 1} onClick={() => setParams({ page: String(page - 1) })} className="font-bold gap-1">
            <DirBack className="size-4" />
            {T.common.prev}
          </Button>
          <span className="font-mono text-sm font-bold text-navy bg-subtle px-3 py-1 rounded-md border border-line" dir="ltr">
            {page} / {totalPages}
          </span>
          <Button
            variant="ghost"
            disabled={page >= totalPages}
            onClick={() => setParams({ page: String(page + 1) })}
            className="font-bold gap-1"
          >
            {T.common.next}
            <DirForward className="size-4" />
          </Button>
        </nav>
      ) : null}
    </div>
  );
}
