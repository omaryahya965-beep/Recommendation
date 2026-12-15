import { describe, expect, it } from "vitest";

import { placeFloating } from "./floating";

const rect = (left: number, top: number, size = 24) => ({ left, top, right: left + size, bottom: top + size });
const box = { width: 256, height: 120 };

describe("placeFloating (D30)", () => {
  for (const width of [375, 768, 1024, 1440]) {
    for (const rtl of [false, true]) {
      it(`stays inside a ${width}px viewport (${rtl ? "rtl" : "ltr"}) from any anchor`, () => {
        const viewport = { width, height: 800 };
        for (const x of [0, 4, width / 2, width - 30, width - 24]) {
          for (const y of [0, 300, 760]) {
            const p = placeFloating(rect(x, y), box, viewport, { rtl });
            const w = Math.min(box.width, p.maxWidth);
            expect(p.left).toBeGreaterThanOrEqual(8);
            expect(p.left + w).toBeLessThanOrEqual(width - 8);
            expect(p.top).toBeGreaterThanOrEqual(8);
            expect(p.top + box.height).toBeLessThanOrEqual(800 - 8);
          }
        }
      });
    }
  }

  it("flips above when there is no room below and aligns with the start edge", () => {
    expect(placeFloating(rect(100, 760), box, { width: 1024, height: 800 }).side).toBe("above");
    expect(placeFloating(rect(100, 100), box, { width: 1024, height: 800 }).left).toBe(100);
    expect(placeFloating(rect(600, 100), box, { width: 1024, height: 800 }, { rtl: true }).left).toBe(624 - 256);
  });

  it("narrows to the viewport on a phone", () => {
    expect(placeFloating(rect(10, 10), { width: 500, height: 80 }, { width: 375, height: 700 }).maxWidth).toBe(359);
  });
});
