/**
 * Table checks shared by the layout specs (QA round 3 D4/D9, review G6):
 * runs in the page; for every visible table in <main>, the issues found
 * (wider than its card, a header broken inside a word, unequal rows, a pill
 * or a date on more than one line, a cell over two lines).
 */
/** Line count of the visible text of an element, ignoring clamped lines. */
export const TABLE_PROBE = () => {
  const lines = (el: Element) => {
    const tops: number[] = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent?.trim()) continue;
      let clip: DOMRect | null = null;
      for (let p = node.parentElement; p && p !== el.parentElement; p = p.parentElement) {
        const style = getComputedStyle(p);
        if (style.overflow !== "visible" || style.overflowY !== "visible" || style.textOverflow === "ellipsis") {
          clip = p.getBoundingClientRect();
          break;
        }
      }
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const rect of range.getClientRects()) {
        if (rect.width < 1 || rect.height < 1) continue;
        if (clip && (rect.top >= clip.bottom - 1 || rect.bottom <= clip.top + 1)) continue;
        if (!tops.some((top) => Math.abs(top - rect.top) < 4)) tops.push(rect.top);
      }
    }
    return tops.length;
  };
  const words = (el: Element) => {
    const broken: string[] = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = node.textContent ?? "";
      const re = /\S+/g;
      for (let m = re.exec(text); m; m = re.exec(text)) {
        const range = document.createRange();
        range.setStart(node, m.index);
        range.setEnd(node, m.index + m[0].length);
        const tops = new Set([...range.getClientRects()].filter((r) => r.width > 0).map((r) => Math.round(r.top)));
        if (tops.size > 1) broken.push(m[0]);
      }
    }
    return broken;
  };
  const tables = [...document.querySelectorAll("main table")].filter((t) => t.getBoundingClientRect().width > 0);
  return tables.map((table) => {
    const card = table.parentElement!;
    const rows = [...table.querySelectorAll("tbody > tr")];
    const issues: string[] = [];
    if (table.scrollWidth > card.clientWidth + 1) issues.push(`table ${table.scrollWidth}px in a ${card.clientWidth}px card`);
    for (const th of table.querySelectorAll("thead th")) {
      const broken = words(th);
      if (broken.length) issues.push(`header "${th.textContent}" breaks inside ${broken.join(", ")}`);
      if (th.getBoundingClientRect().right > card.getBoundingClientRect().right + 1) issues.push(`header "${th.textContent}" hidden`);
    }
    const heights = new Set(rows.map((row) => Math.round(row.getBoundingClientRect().height)));
    if (heights.size > 1) issues.push(`row heights ${[...heights].join("/")}`);
    for (const row of rows) {
      for (const cell of row.querySelectorAll("td")) {
        for (const pill of cell.querySelectorAll("span.rounded-full")) {
          if (lines(pill) > 1) issues.push(`pill "${pill.textContent?.trim()}" ${lines(pill)} lines`);
        }
        for (const date of cell.querySelectorAll("time, span.font-mono[dir=ltr]")) {
          if (lines(date) > 1) issues.push(`date "${date.textContent?.trim()}" ${lines(date)} lines`);
        }
        const n = lines(cell);
        if (n > 2) issues.push(`cell "${cell.textContent?.trim().slice(0, 40)}" ${n} lines`);
      }
    }
    return { rows: rows.length, issues: issues.slice(0, 8) };
  });
};

