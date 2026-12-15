/**
 * Column widths for register tables, from the text they must hold (QA round 3,
 * D4/D9). Round 2 used fixed rem widths that fit the local data; live data
 * with the longest English status labels and month names wrapped pills to
 * three lines and dates to four. Widths are now measured in the page's own
 * font, for the current language:
 *
 * - a status column fits the longest status label on one line;
 * - a date column fits the longest date of the year (the 28th of each month);
 * - every column is at least as wide as the longest word of its header, so a
 *   header never breaks inside a word.
 *
 * Tables render only in the browser (behind the signed-in shell), so the
 * canvas is available; elsewhere, and until the web font has loaded (review
 * G6), a conservative estimate is used. Components that size columns call
 * `useFontsReady()` so they render again with real measurements.
 */
import { useEffect, useState } from "react";

import { formatTableDate } from "./format";
import { STATUS_LABELS } from "./i18n";
import { getLocale } from "./i18n/store";

/** px-3 on each side of a cell. */
export const CELL_PADDING = 24;
/** A status pill around its text: px-2.5, the dot and its gap, the border. */
export const PILL_CHROME = 20 + 8 + 6 + 2;

const fonts: Record<string, string> = {};
const widths = new Map<string, number>();
let canvas: CanvasRenderingContext2D | null | undefined;

function family(kind: "sans" | "mono"): string {
  if (fonts[kind]) return fonts[kind];
  if (typeof document === "undefined") return "sans-serif";
  const probe = document.createElement("span");
  if (kind === "mono") probe.className = "font-mono";
  document.body.appendChild(probe);
  fonts[kind] = getComputedStyle(probe).fontFamily || "sans-serif";
  probe.remove();
  return fonts[kind];
}

/**
 * Width of an average glyph, as a share of the font size, used until the web
 * font has loaded. Deliberately wide (bold Latin capitals and Arabic run
 * about 0.6), so an estimate never makes a column too narrow.
 */
const ESTIMATE_EM = 0.72;

// Review G6: a face is fetched only when first used, and until then
// `document.fonts.status` can already read "loaded" while a canvas measures
// the fallback font. Each font spec is checked on its own
// (`document.fonts.check`) and, when not loaded yet, loaded; the tables that
// used an estimate render again when it arrives (`useFontsReady`).
const listeners = new Set<() => void>();
const pending = new Set<string>();
let version = 0;

function faceLoaded(spec: string): boolean {
  if (typeof document === "undefined" || !("fonts" in document)) return false;
  if (document.fonts.check(spec)) return true;
  if (!pending.has(spec)) {
    pending.add(spec);
    document.fonts.load(spec).then(
      () => {
        pending.delete(spec);
        version += 1;
        listeners.forEach((listener) => listener());
      },
      () => pending.delete(spec)
    );
  }
  return false;
}

/** Whether every font the tables measure with is loaded. */
export function fontsReady(): boolean {
  return faceLoaded(`600 11px ${family("sans")}`) && faceLoaded(`500 12.5px ${family("mono")}`);
}

/** Rendered width of `text` in `font` ("600 11px"), in px, rounded up. */
export function textWidth(text: string, font: string, kind: "sans" | "mono" = "sans", letterSpacingPx = 0): number {
  const key = `${kind}|${font}|${letterSpacingPx}|${text}`;
  const known = widths.get(key);
  if (known !== undefined) return known;
  const spec = `${font} ${family(kind)}`;
  const measured = faceLoaded(spec);
  if (measured && canvas === undefined) canvas = document.createElement("canvas").getContext("2d");
  let width: number;
  if (measured && canvas) {
    canvas.font = spec;
    width = canvas.measureText(text).width;
  } else {
    const size = Number(/(\d+(?:\.\d+)?)px/.exec(font)?.[1] ?? 13);
    width = text.length * size * ESTIMATE_EM;
  }
  width = Math.ceil(width + letterSpacingPx * text.length);
  // Only real measurements are cached; an estimate is replaced once the
  // face has loaded.
  if (measured) widths.set(key, width);
  return width;
}

/** The widest of `labels` as a one-line status pill cell. */
export function pillColumnPx(labels: string[]): number {
  return Math.max(0, ...labels.map((label) => textWidth(label, "600 11px"))) + PILL_CHROME + CELL_PADDING;
}

/** A status column: the longest status label of the current language. */
export function statusColumnPx(extra: string[] = []): number {
  return pillColumnPx([...Object.values(STATUS_LABELS), ...extra]);
}

/** A date column: the longest table date of the year in the current language. */
export function dateColumnPx(font = "500 12.5px"): number {
  const year = new Date().getFullYear();
  const dates = Array.from({ length: 12 }, (_, month) =>
    formatTableDate(`${year}-${String(month + 1).padStart(2, "0")}-28`)
  );
  return Math.max(...dates.map((date) => textWidth(date, font, "mono"))) + CELL_PADDING;
}

/** A header's longest word (bold, uppercase, tracked), so it never breaks mid-word. */
export function headerMinPx(header: string): number {
  const words = header.toLocaleUpperCase(getLocale()).split(/\s+/);
  return Math.max(0, ...words.map((word) => textWidth(word, "700 11.5px", "sans", 11.5 * 0.05))) + CELL_PADDING;
}

/** A record-number column ("REC-0042", bold mono chip). */
export function recordColumnPx(prefix = "REC"): number {
  return textWidth(`${prefix}-0000`, "700 12.5px", "mono") + 12 + CELL_PADDING;
}

/** A risk badge column (bold 11.5px label with a 14px icon). */
export function riskColumnPx(labels: string[]): number {
  return Math.max(0, ...labels.map((label) => textWidth(label, "700 11.5px", "sans", 11.5 * 0.025))) + 20 + 14 + 6 + 2 + CELL_PADDING;
}

/** Renders the caller again whenever a face the tables measure with has
 * loaded (review G6). Returns a counter, for effects that depend on it. */
export function useFontsReady(): number {
  const [seen, setSeen] = useState(version);
  useEffect(() => {
    const listener = () => setSeen(version);
    listeners.add(listener);
    if (seen !== version) listener();
    return () => {
      listeners.delete(listener);
    };
  }, [seen]);
  return seen;
}
