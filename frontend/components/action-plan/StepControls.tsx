"use client";

import { Check, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/Base";
import { cn } from "@/lib/cn";
import type { WorkflowAction } from "@/lib/hooks";
import { T, useI18n } from "@/lib/i18n";
import type { ActionStep } from "@/lib/types";
import type { StepState } from "@/lib/case";

/** Quiet time after the last change before a keyboard/drag change is saved. */
export const PROGRESS_SAVE_DELAY_MS = 700;

/**
 * Step progress (D15). Every key press or drag moves the value at once; the
 * value is saved once, when the user stops (PROGRESS_SAVE_DELAY_MS of quiet),
 * releases the pointer or leaves the control. So five arrow presses are five
 * steps on screen and one save (one history entry). The control is never
 * disabled or remounted by a save in flight, so focus and key presses are
 * never lost; a new server value is taken over only when nothing is pending.
 */
export function ProgressSlider({
  initial,
  disabled,
  label,
  onCommit,
  onLive,
  className,
}: {
  initial: number;
  disabled: boolean;
  label: string;
  onCommit: (value: number) => void;
  /** The value on screen, before it is saved (for the step's state label). */
  onLive?: (value: number | null) => void;
  className?: string;
}) {
  const [value, setValue] = useState(initial);
  const [seen, setSeen] = useState(initial);
  const [dirty, setDirty] = useState(false);
  if (initial !== seen) {
    setSeen(initial);
    if (!dirty) setValue(initial);
  }
  const timer = useRef<number | null>(null);
  const cancel = () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = null;
  };
  useEffect(() => cancel, []);

  const flush = (next: number) => {
    cancel();
    setDirty(false);
    onLive?.(null);
    if (next !== seen) onCommit(next);
  };
  const change = (next: number) => {
    setValue(next);
    setDirty(true);
    onLive?.(next);
    cancel();
    timer.current = window.setTimeout(() => flush(next), PROGRESS_SAVE_DELAY_MS);
  };

  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <input
        type="range"
        name="progress"
        min={0}
        max={100}
        step={10}
        value={value}
        disabled={disabled}
        onChange={(event) => change(Number(event.currentTarget.value))}
        onPointerUp={(event) => flush(Number(event.currentTarget.value))}
        onBlur={(event) => {
          if (dirty) flush(Number(event.currentTarget.value));
        }}
        className="h-2 w-full min-w-24 cursor-pointer appearance-none rounded-lg bg-line accent-primary disabled:cursor-not-allowed"
        aria-label={label}
        aria-valuetext={`${value}%`}
      />
      <span className="w-10 shrink-0 font-mono text-[12px] font-bold text-navy" dir="ltr">
        {value}%
      </span>
    </span>
  );
}

/** Progress slider plus the done toggle for one step. */
export function StepControls({
  step,
  state,
  action,
  onLive,
  className,
}: {
  step: ActionStep;
  state: StepState;
  action: WorkflowAction;
  onLive?: (value: number | null) => void;
  className?: string;
}) {
  useI18n();
  // The workflow action runs one request at a time (double-submit guard), so
  // progress changes made while one is saving are merged and sent when it
  // settles: the latest value always reaches the server.
  const sending = useRef(false);
  const queued = useRef<Record<string, unknown> | null>(null);
  const post = (body: Record<string, unknown>) => {
    if (sending.current) {
      queued.current = { ...queued.current, ...body };
      return;
    }
    sending.current = true;
    action.mutation.mutate(
      { path: `steps/${step.id}/progress/`, body },
      {
        onSettled: () => {
          sending.current = false;
          const next = queued.current;
          queued.current = null;
          if (next) post(next);
        },
      }
    );
  };

  if (state === "blocked") return null;

  return (
    <div className={cn("flex flex-wrap items-center gap-3", className)}>
      <ProgressSlider
        initial={step.progress_percent}
        disabled={step.is_done}
        label={`${T.plan.progress}: ${step.title}`}
        onCommit={(value) => post({ progress_percent: value })}
        onLive={onLive}
        className="min-w-0 flex-1"
      />
      <Button
        type="button"
        variant={step.is_done ? "ghost" : "secondary"}
        className="min-h-10 px-3.5 py-1.5 text-xs font-bold"
        disabled={action.mutation.isPending}
        onClick={() => post({ is_done: !step.is_done, progress_percent: step.is_done ? 0 : 100 })}
      >
        {step.is_done ? <RotateCcw className="size-3.5" aria-hidden /> : <Check className="size-3.5" aria-hidden />}
        {step.is_done ? T.plan.markUndone : T.plan.markDone}
      </Button>
    </div>
  );
}
