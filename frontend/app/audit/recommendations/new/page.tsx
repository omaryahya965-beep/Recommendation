"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect } from "react";

import { RecommendationWizard } from "@/components/recommendation/RecommendationWizard";
import { DashboardSkeleton } from "@/components/ui/EmptyState";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { AuditReport } from "@/lib/types";

function NewRecommendation() {
  const presetReport = useSearchParams().get("report") ?? "";
  const router = useRouter();
  const preset = /^\d+$/.test(presetReport) ? presetReport : "";
  const { data, isLoading } = useQuery({
    queryKey: ["report", preset, "wizard-gate"],
    queryFn: () => api<AuditReport>(`/api/reports/${preset}/`),
    enabled: Boolean(preset),
    retry: false,
  });
  // D21: a sent or ratified report takes no new recommendations. Back to the
  // report, which says why.
  const locked = Boolean(data && data.status !== "draft");
  useEffect(() => {
    if (locked && data) router.replace(`/audit/reports/${data.id}?notice=report_locked`);
  }, [locked, data, router]);
  if (preset && (isLoading || locked)) return <DashboardSkeleton />;
  return <RecommendationWizard mode="create" presetReport={preset} />;
}

export default function NewRecommendationPage() {
  useI18n();
  return (
    <Suspense fallback={<DashboardSkeleton />}>
      <NewRecommendation />
    </Suspense>
  );
}
