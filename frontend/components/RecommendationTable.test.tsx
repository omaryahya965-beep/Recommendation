import { render, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { RecommendationListItem } from "@/lib/types";

import { RecommendationTable, showsRecurrenceBadge } from "./RecommendationTable";

vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => <a href={href}>{children}</a>,
}));

function item(id: number, is_recurring: boolean, recurrence_confirmed: boolean) {
  return {
    id,
    title: `Case ${id}`,
    status: "pending_council",
    risk_level: "high",
    department_name: "Finance",
    responsible_employee: id === 1 ? "Rana" : null,
    is_recurring,
    recurrence_confirmed,
    deadline: null,
    deadline_source: null,
    overdue: false,
    waiting_on: "council",
  } as unknown as RecommendationListItem;
}

describe("RecommendationTable (review G6)", () => {
  it("flags only an unconfirmed recurrence, the same in the card and the table", () => {
    expect(showsRecurrenceBadge({ is_recurring: true, recurrence_confirmed: false })).toBe(true);
    expect(showsRecurrenceBadge({ is_recurring: true, recurrence_confirmed: true })).toBe(false);
    expect(showsRecurrenceBadge({ is_recurring: false, recurrence_confirmed: false })).toBe(false);

    const items = [item(1, true, false), item(2, true, true), item(3, false, false)];
    const { container } = render(<RecommendationTable items={items} detailHref={(i) => `/c/${i.id}`} />);
    const cards = within(container.querySelector('[data-testid="case-cards"]') as HTMLElement);
    const table = within(container.querySelector("table") as HTMLElement);
    expect(cards.queryAllByTestId("recurrence-badge")).toHaveLength(1);
    expect(table.queryAllByTestId("recurrence-badge")).toHaveLength(1);
  });

  it("keeps the responsible employee in the table (second line of the title)", () => {
    const { container } = render(<RecommendationTable items={[item(1, false, false)]} detailHref={() => "/c/1"} />);
    expect((container.querySelector("table") as HTMLElement).textContent).toContain("Rana");
  });
});
