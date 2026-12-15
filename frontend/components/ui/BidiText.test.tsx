import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { BidiText } from "./BidiText";

describe("BidiText (D11)", () => {
  it("takes its direction from the text and isolates record numbers", () => {
    const { container } = render(<BidiText text="REC-0049 - أعاد المجلس فتح التوصية، راجع RPT-0005." />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.getAttribute("dir")).toBe("auto");
    const refs = [...root.querySelectorAll("bdi")].map((el) => [el.textContent, el.getAttribute("dir")]);
    expect(refs).toEqual([["REC-0049", "ltr"], ["RPT-0005", "ltr"]]);
    expect(root.textContent).toBe("REC-0049 - أعاد المجلس فتح التوصية، راجع RPT-0005.");
  });
});
