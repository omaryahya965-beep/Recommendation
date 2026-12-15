import { describe, expect, it } from "vitest";

import { afterLogin, loginUrl, safeNextPath } from "./redirect";

describe("deep links through login (D27)", () => {
  it("keeps a same-origin relative path with its query and hash", () => {
    expect(safeNextPath("/audit/recommendations/42?section=evidence#top")).toBe(
      "/audit/recommendations/42?section=evidence#top"
    );
  });

  it("refuses every open-redirect form", () => {
    for (const bad of [
      "https://evil.example/x",
      "http://evil.example",
      "//evil.example/path",
      "///evil.example",
      "/\\evil.example",
      "\\\\evil.example",
      "javascript:alert(1)",
      "/\t/evil.example",
      "/\n/evil.example",
      " /audit/dashboard",
      "audit/dashboard",
      "",
      null,
      "/login?next=/audit/dashboard",
    ]) {
      expect(safeNextPath(bad), String(bad)).toBeNull();
    }
  });

  it("builds the login URL and lands only inside the role's area", () => {
    expect(loginUrl("/council/recommendations/7")).toBe("/login?next=%2Fcouncil%2Frecommendations%2F7");
    expect(loginUrl("https://evil.example")).toBe("/login");
    expect(afterLogin("council", "/council/recommendations/7", "/council/pending-approvals")).toBe("/council/recommendations/7");
    expect(afterLogin("employee", "/audit/dashboard", "/employee/my-tasks")).toBe("/employee/my-tasks");
    expect(afterLogin("audit", "//evil.example", "/audit/dashboard")).toBe("/audit/dashboard");
  });
});
