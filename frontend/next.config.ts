import type { NextConfig } from "next";

import { assertBuildEnv, securityHeaders } from "./lib/securityHeaders";

// Security headers (QA round 3 D12, review G5): lib/securityHeaders.ts; the
// policies, the report endpoint and the switch to enforcement are in
// docs/security-csp.md. A Vercel build without NEXT_PUBLIC_API_URL fails here.
assertBuildEnv(process.env);

const nextConfig: NextConfig = {
  // The Playwright suite builds into its own directory (NEXT_DIST_DIR=.next-e2e)
  // with the local E2E API baked in, so it never overwrites a developer build.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  env: {
    // Always define these so Next inlines them at build time. An *undefined*
    // NEXT_PUBLIC_* variable is left as a runtime `process.env` lookup, which
    // stops the bundler folding `flag === "true"` to a constant and dropping
    // the demo-login block. Default: OFF.
    NEXT_PUBLIC_ENABLE_DEMO_LOGIN: process.env.NEXT_PUBLIC_ENABLE_DEMO_LOGIN ?? "false",
    NEXT_PUBLIC_DEMO_PASSWORD: process.env.NEXT_PUBLIC_DEMO_PASSWORD ?? "",
  },
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: securityHeaders(process.env),
      },
    ];
  },
};

export default nextConfig;
