"use client";

import { useEffect, useRef, useState } from "react";

/**
 * Where register tables replace card lists (review G6, one threshold for
 * every register). Each table's minimum width is the sum of its columns,
 * measured from the longest real label, date and header of the current
 * language (lib/tableMetrics.ts, components/ui/Ledger.tsx). Every table
 * below fits the content width at a 1280 px viewport in both languages
 * (e2e/review-g6-layout.spec.ts checks 1280, 1366, 1440 and 1536), so the
 * table starts at Tailwind's `xl` (1280 px); below it, the card list.
 *
 * The class names are literal so Tailwind generates them.
 */
export const TABLE_MIN_VIEWPORT_PX = 1280;

/** The table's wrapper: shown from 1280 px. */
export const TABLE_VIEW = "hidden xl:block";
/** A card list that the table replaces from 1280 px. */
export const CARDS_BELOW_TABLE = "xl:hidden";
/** The list/compact toggle: only where the table exists. */
export const TABLE_TOGGLE = "hidden xl:flex";

/**
 * For a table embedded in a column of unknown width (the council's pending
 * reports, the AI insights): whether the element is at least `minWidth` px
 * wide. `null` until measured, when callers fall back to the viewport
 * threshold above.
 */
export function useFitsWidth<T extends HTMLElement>(minWidth: number) {
  const ref = useRef<T | null>(null);
  const [width, setWidth] = useState<number | null>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return { ref, fits: width === null ? null : width >= minWidth };
}
