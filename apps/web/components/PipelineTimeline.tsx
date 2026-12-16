"use client";

import { useMemo } from "react";

import { humanizeToken } from "@/lib/format";
import type { StreamTransitionEvent } from "@/lib/types";

interface PipelineTimelineProps {
  events: StreamTransitionEvent[];
  loading: boolean;
  terminalState?: string | null;
}

const STAGES = [
  { key: "triage", label: "Triage" },
  { key: "context_build", label: "Context" },
  { key: "generate", label: "Generate" },
  { key: "validate", label: "Validate" },
  { key: "cost_check", label: "Cost check" },
  { key: "execute", label: "Execute" },
  { key: "present", label: "Present" },
] as const;

const TERMINAL_SUCCESS = new Set(["done", "done_with_warnings"]);

export default function PipelineTimeline({
  events,
  loading,
  terminalState,
}: PipelineTimelineProps) {
  const { sortedEvents, lastStage, counts } = useMemo(() => {
    const ordered = [...events].sort((a, b) => a.seq - b.seq);
    const stageCounts = new Map<string, number>();
    for (const event of ordered) {
      if (STAGES.some((stage) => stage.key === event.to_state)) {
        stageCounts.set(event.to_state, (stageCounts.get(event.to_state) ?? 0) + 1);
      }
    }
    const canonical = ordered.filter((event) =>
      STAGES.some((stage) => stage.key === event.to_state),
    );
    return {
      sortedEvents: ordered,
      lastStage: canonical.length > 0 ? canonical[canonical.length - 1].to_state : null,
      counts: stageCounts,
    };
  }, [events]);

  const terminal = terminalState ?? null;
  const terminalIsError = Boolean(terminal && !TERMINAL_SUCCESS.has(terminal));
  const latestEvent = sortedEvents.length > 0 ? sortedEvents[sortedEvents.length - 1] : null;

  return (
    <section className="rounded-2xl border border-[var(--border)] bg-[var(--bg-elevated)]/90 p-4 shadow-sm backdrop-blur sm:p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-[var(--text)]">Pipeline timeline</h2>
          <p className="text-xs text-[var(--text-muted)]">
            Live state-machine transitions from the orchestrator
          </p>
        </div>
        {terminal ? (
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${
              terminalIsError
                ? "bg-[var(--danger-light)] text-[var(--danger-text)] ring-1 ring-[var(--danger)]/30"
                : terminal === "done_with_warnings"
                  ? "bg-[var(--warning-light)] text-[var(--warning-text)] ring-1 ring-[var(--warning)]/30"
                  : "bg-[var(--success-light)] text-[var(--success-text)] ring-1 ring-[var(--success)]/30"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                terminalIsError
                  ? "bg-[var(--danger)]"
                  : terminal === "done_with_warnings"
                    ? "bg-[var(--warning)]"
                    : "bg-[var(--success)]"
              }`}
            />
            {humanizeToken(terminal)}
          </span>
        ) : loading ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--primary-light)] px-2.5 py-1 text-xs font-semibold text-[var(--primary-text)] ring-1 ring-[var(--primary)]/30">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--primary)]" />
            Running
          </span>
        ) : (
          <span className="text-xs text-[var(--text-muted)]">Waiting for a question</span>
        )}
      </div>

      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {STAGES.map((stage, index) => {
          const count = counts.get(stage.key) ?? 0;
          const visited = count > 0;
          const isCurrent = loading && lastStage === stage.key;
          const stageEvents = sortedEvents.filter((event) => event.to_state === stage.key);
          const latestStageEvent =
            stageEvents.length > 0 ? stageEvents[stageEvents.length - 1] : null;
          const isFailed =
            !loading &&
            terminalIsError &&
            lastStage === stage.key &&
            terminal !== "needs_clarification";

          return (
            <li
              key={stage.key}
              title={latestStageEvent?.detail ?? undefined}
              className={`relative rounded-xl border p-2.5 transition ${
                isFailed
                  ? "border-[var(--danger)]/30 bg-[var(--danger-light)]"
                  : isCurrent
                    ? "stage-active border-[var(--primary)] bg-[var(--primary-light)]"
                    : visited
                      ? "border-[var(--success)]/30 bg-[var(--success-light)]/70"
                      : "border-[var(--border)] bg-[var(--bg-muted)]/80"
              }`}
            >
              <div className="flex items-center justify-between gap-1">
                <span
                  className={`flex h-5 w-5 items-center justify-center rounded-full text-[10px] font-bold ${
                    isFailed
                      ? "bg-[var(--danger)] text-[var(--text-inverse)]"
                      : isCurrent
                        ? "bg-[var(--primary)] text-[var(--text-inverse)]"
                        : visited
                          ? "bg-[var(--success)] text-[var(--text-inverse)]"
                          : "bg-[var(--bg-muted)] text-[var(--text-muted)]"
                  }`}
                >
                  {isFailed ? "!" : visited ? "✓" : index + 1}
                </span>
                {count > 1 ? (
                  <span className="rounded-full bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--text-muted)] ring-1 ring-[var(--border)]">
                    ×{count}
                  </span>
                ) : null}
              </div>
              <p
                className={`mt-2 truncate text-xs font-semibold ${
                  isFailed
                    ? "text-[var(--danger-text)]"
                    : isCurrent
                      ? "text-[var(--primary-text)]"
                      : visited
                        ? "text-[var(--success-text)]"
                        : "text-[var(--text-muted)]"
                }`}
              >
                {stage.label}
              </p>
              <p className="mt-0.5 truncate text-[10px] text-[var(--text-muted)]">
                {latestStageEvent
                  ? latestStageEvent.detail || "completed"
                  : isCurrent
                    ? "in progress…"
                    : "pending"}
              </p>
            </li>
          );
        })}
      </ol>

      {latestEvent && latestEvent.to_state !== lastStage ? (
        <p className="mt-3 text-xs text-[var(--text-muted)]">
          Latest transition:{" "}
          <span className="font-mono font-medium text-[var(--text)]">
            {latestEvent.from_state ?? "START"} → {latestEvent.to_state}
          </span>{" "}
          {latestEvent.detail ? `— ${latestEvent.detail}` : ""}
        </p>
      ) : null}
    </section>
  );
}