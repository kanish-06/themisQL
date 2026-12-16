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
    <section className="rounded-2xl border border-slate-200 bg-white/90 p-4 shadow-sm backdrop-blur sm:p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">Pipeline timeline</h2>
          <p className="text-xs text-slate-500">
            Live state-machine transitions from the orchestrator
          </p>
        </div>
        {terminal ? (
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${
              terminalIsError
                ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                : terminal === "DONE_WITH_WARNINGS"
                  ? "bg-amber-50 text-amber-800 ring-1 ring-amber-200"
                  : "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                terminalIsError
                  ? "bg-rose-500"
                  : terminal === "DONE_WITH_WARNINGS"
                    ? "bg-amber-500"
                    : "bg-emerald-500"
              }`}
            />
            {humanizeToken(terminal)}
          </span>
        ) : loading ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-1 text-xs font-semibold text-indigo-700 ring-1 ring-indigo-200">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-indigo-500" />
            Running
          </span>
        ) : (
          <span className="text-xs text-slate-400">Waiting for a question</span>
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
            terminal !== "NEEDS_CLARIFICATION";

          return (
            <li
              key={stage.key}
              title={latestStageEvent?.detail ?? undefined}
              className={`relative rounded-xl border p-2.5 transition ${
                isFailed
                  ? "border-rose-300 bg-rose-50"
                  : isCurrent
                    ? "stage-active border-indigo-400 bg-indigo-50"
                    : visited
                      ? "border-emerald-200 bg-emerald-50/70"
                      : "border-slate-200 bg-slate-50/80"
              }`}
            >
              <div className="flex items-center justify-between gap-1">
                <span
                  className={`flex h-5 w-5 items-center justify-center rounded-full text-[10px] font-bold ${
                    isFailed
                      ? "bg-rose-600 text-white"
                      : isCurrent
                        ? "bg-indigo-600 text-white"
                        : visited
                          ? "bg-emerald-600 text-white"
                          : "bg-slate-200 text-slate-500"
                  }`}
                >
                  {isFailed ? "!" : visited ? "✓" : index + 1}
                </span>
                {count > 1 ? (
                  <span className="rounded-full bg-white px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 ring-1 ring-slate-200">
                    ×{count}
                  </span>
                ) : null}
              </div>
              <p
                className={`mt-2 truncate text-xs font-semibold ${
                  isFailed
                    ? "text-rose-800"
                    : isCurrent
                      ? "text-indigo-800"
                      : visited
                        ? "text-emerald-800"
                        : "text-slate-500"
                }`}
              >
                {stage.label}
              </p>
              <p className="mt-0.5 truncate text-[10px] text-slate-500">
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
        <p className="mt-3 text-xs text-slate-500">
          Latest transition:{" "}
          <span className="font-mono font-medium text-slate-700">
            {latestEvent.from_state ?? "START"} → {latestEvent.to_state}
          </span>{" "}
          {latestEvent.detail ? `— ${latestEvent.detail}` : ""}
        </p>
      ) : null}
    </section>
  );
}
