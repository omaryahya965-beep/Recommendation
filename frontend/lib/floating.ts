/**
 * Where to put a floating box (tooltip, popover) next to its anchor so it is
 * always inside the viewport (QA round 3, D30). No dependency: the rules are
 * the usual flip / shift / clamp.
 *
 * - vertical: below the anchor; above it when there is more room there;
 * - horizontal: aligned with the anchor's start edge (right edge in RTL),
 *   shifted back inside the viewport when it would cross an edge;
 * - never closer than `margin` to an edge; a box wider than the viewport is
 *   narrowed to fit (the caller applies `maxWidth`).
 */
export interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface Placement {
  left: number;
  top: number;
  maxWidth: number;
  side: "below" | "above";
}

export function placeFloating(
  anchor: Rect,
  size: { width: number; height: number },
  viewport: { width: number; height: number },
  options: { rtl?: boolean; gap?: number; margin?: number } = {}
): Placement {
  const gap = options.gap ?? 6;
  const margin = options.margin ?? 8;
  const maxWidth = Math.max(0, viewport.width - margin * 2);
  const width = Math.min(size.width, maxWidth);

  const below = viewport.height - anchor.bottom - gap - margin;
  const above = anchor.top - gap - margin;
  const side = size.height <= below || below >= above ? "below" : "above";
  let top = side === "below" ? anchor.bottom + gap : anchor.top - gap - size.height;
  top = Math.min(Math.max(top, margin), Math.max(margin, viewport.height - margin - size.height));

  let left = options.rtl ? anchor.right - width : anchor.left;
  left = Math.min(Math.max(left, margin), viewport.width - margin - width);
  return { left, top, maxWidth, side };
}
