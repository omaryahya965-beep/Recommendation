"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { SessionNotice } from "@/components/shell/SessionNotice";
import { UnsavedChangesDialog } from "@/components/shell/UnsavedChangesDialog";
import { LocaleBridge } from "@/lib/i18n";
import { GC_TIME } from "@/lib/queryPolicy";
import { installValidityMessages } from "@/lib/validation";

export default function Providers({ children }: { children: React.ReactNode }) {
  // Per-resource freshness lives in lib/queryPolicy.ts. Focus refetching is
  // opt-in there: some queries (AI analyses) are expensive to regenerate.
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 30_000, gcTime: GC_TIME, retry: 1, refetchOnWindowFocus: false },
        },
      })
  );
  // D5: native validation bubbles in the UI language, for every form.
  useEffect(() => installValidityMessages(), []);
  return (
    <QueryClientProvider client={client}>
      <LocaleBridge>
        <SessionNotice />
        <UnsavedChangesDialog />
        {children}
      </LocaleBridge>
    </QueryClientProvider>
  );
}
