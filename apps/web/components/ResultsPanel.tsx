"use client";

import { useState } from "react";

import { isAnswered } from "@/lib/format";
import type { AskResponse } from "@/lib/types";

import DataTable from "./DataTable";
import ProvenanceDrawer from "./ProvenanceDrawer";
import SummaryCallout from "./SummaryCallout";
import WarningBanners from "./WarningBanners";

interface ResultsPanelProps {
  response: AskResponse;
  onReloadResponse: (response: AskResponse) => void;
}

export default function ResultsPanel({ response, onReloadResponse }: ResultsPanelProps) {
  const [drawerOpen, setDrawerOpen] = useState(false);

  if (!isAnswered(response)) {
    return null;
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--border)] bg-[var(--bg-elevated)] px-4 py-3 shadow-sm sm:px-5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--success-light)] px-2.5 py-1 text-xs font-semibold text-[var(--success-text)] ring-1 ring-[var(--success)]/30">
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--success)]" />
            Answer ready
          </span>
          <span className="text-xs text-[var(--text-muted)]">
            {response.provenance?.config ?? "C0"} ·{" "}
            {response.provenance?.model ?? "unknown model"}
          </span>
          {response.request_id ? (
            <span className="font-mono text-[10px] text-[var(--text-muted)]">
              {response.request_id.slice(0, 8)}…
            </span>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--bg-elevated)] px-3 py-1.5 text-xs font-semibold text-[var(--text-muted)] transition hover:border-[var(--primary)] hover:bg-[var(--primary-light)] hover:text-[var(--primary)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
        >
          Inspect provenance &amp; replay
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            className="h-3.5 w-3.5"
            aria-hidden="true"
          >
            <path d="m9 18 6-6-6-6" />
          </svg>
        </button>
      </div>

      <WarningBanners
        warnings={response.warnings}
        terminalState={response.terminal_state}
        grounding={response.grounding}
      />
      <SummaryCallout
        summary={response.summary}
        grounding={response.grounding}
        rowCount={response.row_count}
        truncated={response.truncated}
      />
      <DataTable
        columns={response.columns}
        rows={response.rows}
        truncated={response.truncated}
        rowCount={response.row_count}
        exportName={`themisql-${response.request_id ?? "answer"}`}
      />

      <ProvenanceDrawer
        response={response}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onReloadResponse={onReloadResponse}
      />
    </div>
  );
}