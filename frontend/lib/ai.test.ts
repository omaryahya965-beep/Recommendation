import { describe, expect, it } from "vitest";

import { aiInsightsQueryKey } from "./ai";

describe("AI insights query key (review G3)", () => {
  it("separates two users of the same role and language", () => {
    expect(aiInsightsQueryKey("department_head", 4, "ar")).not.toEqual(aiInsightsQueryKey("department_head", 9, "ar"));
    expect(aiInsightsQueryKey("department_head", 4, "ar")).toEqual(["ai-insights", 4, "department_head", "ar"]);
  });
});
