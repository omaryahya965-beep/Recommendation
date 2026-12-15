"use client";

import type { Role } from "@/lib/types";

export function uiLanguage(): "ar" | "en" {
  if (typeof document === "undefined") return "ar";
  return document.documentElement.lang?.toLowerCase().startsWith("en") ? "en" : "ar";
}

export const AI_INSIGHTS_STALE_MS = 5 * 60_000;

/** Review G3: keyed by the signed-in user too, never shared between users. */
export function aiInsightsQueryKey(role: Role, userId: number | null, lang: string = uiLanguage()) {
  return ["ai-insights", userId, role, lang] as const;
}

export function aiInsightsPath(lang: string = uiLanguage()) {
  return `/api/ai/dashboard/insights/?language=${encodeURIComponent(lang)}`;
}
