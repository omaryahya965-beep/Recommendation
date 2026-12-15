import { describe, expect, it } from "vitest";

import { assertBuildEnv, enforcedPolicy, reportOnlyPolicy, securityHeaders } from "./securityHeaders";

const API = "https://api.example.org";

function directive(policy: string, name: string) {
  return policy.split("; ").find((part) => part.startsWith(`${name} `)) ?? "";
}

describe("security headers (review G5)", () => {
  it("lets signed Cloudinary images and PDFs load, reported and enforced", () => {
    for (const policy of [reportOnlyPolicy(API), enforcedPolicy(API, "abc")]) {
      expect(directive(policy, "img-src")).toContain("https://api.cloudinary.com");
      expect(directive(policy, "frame-src")).toContain("https://api.cloudinary.com");
      expect(directive(policy, "connect-src")).toContain(API);
    }
    expect(directive(enforcedPolicy(API, "abc"), "script-src")).toBe("script-src 'self' 'nonce-abc' 'strict-dynamic'");
  });

  it("reports violations to the API", () => {
    const headers = Object.fromEntries(securityHeaders({ NEXT_PUBLIC_API_URL: `${API}/` }).map((h) => [h.key, h.value]));
    expect(headers["Content-Security-Policy-Report-Only"]).toContain(`report-uri ${API}/api/csp-report/`);
    // report-uri only: with report-to, Chromium ignores report-uri.
    expect(headers["Content-Security-Policy-Report-Only"]).not.toContain("report-to");
    expect(headers["X-Frame-Options"]).toBe("DENY");
  });

  it("fails a Vercel build without the API URL", () => {
    expect(() => assertBuildEnv({ VERCEL: "1" })).toThrow(/NEXT_PUBLIC_API_URL/);
    expect(() => assertBuildEnv({ VERCEL: "1", NEXT_PUBLIC_API_URL: "not a url" })).toThrow(/NEXT_PUBLIC_API_URL/);
    expect(() => assertBuildEnv({ VERCEL: "1", NEXT_PUBLIC_API_URL: API })).not.toThrow();
    expect(() => assertBuildEnv({})).not.toThrow();
  });
});
