"use client";

import type { ReactNode } from "react";

import type { GroundingResponse } from "@/lib/types";

interface SummaryCalloutProps {
  summary: string | null;
  grounding: GroundingResponse | null;
  rowCount: number;
  truncated: boolean;
}

function renderInlineMarkdown(text: string): ReactNode[] {
  return text.split(/(`[^`]+`)/g).map((part, index) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={`${index}-${part}`}
          className="rounded bg-[var(--primary-light)] px-1 py-0.5 font-mono text-[0.85em] text-[var(--primary-text)]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={`${index}-${part}`}>{part}</span>;
  });
}

export default function SummaryCallout({
  summary,
  grounding,
  rowCount,
  truncated,
}: SummaryCalloutProps) {
  const groundingPassed = grounding?.passed === true;
  const groundingFailed = grounding?.passed === false;

  return (
    <section
      className={`rounded-2xl border p-4 sm:p-5 ${
        groundingFailed
          ? "border-[var(--warning)]/30 bg-[var(--warning-light)]/80"
          : "border-[var(--primary)]/30 bg-gradient-to-br from-[var(--primary-light)] via-[var(--bg-elevated)] to-[var(--info-light)]"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--primary)] text-[var(--text-inverse)] shadow-sm">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              className="h-4 w-4"
              aria-hidden="true"
            >
              <path d="M12 3 4 7v5c0 4.5 3.2 7.7 8 9 4.8-1.3 8-4.5 8-9V7l-8-4Z" />
              <path d="m8.5 12 2.2 2.2 4.8-4.8" />
            </svg>
          </span>
          <h2 className="text-sm font-semibold text-[var(--text)]">Grounded summary</h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {grounding ? (
            <span
              className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-semibold ${
                groundingPassed
                  ? "bg-[var(--success-light)] text-[var(--success-text)] ring-1 ring-[var(--success)]/30"
                  : "bg-[var(--warning-light)] text-[var(--warning-text)] ring-1 ring-[var(--warning)]/30"
              }`}
            >
              {groundingPassed ? "✓ Programmatically grounded" : "Summary withheld"}
            </span>
          ) : (
            <span className="rounded-full bg-[var(--bg-muted)] px-2.5 py-1 text-[11px] font-semibold text-[var(--text-muted)]">
              Table-only answer
            </span>
          )}
          <span className="text-[11px] text-[var(--text-muted)]">
            {rowCount} {rowCount === 1 ? "row" : "rows"}
            {truncated ? " · truncated to row cap" : ""}
          </span>
        </div>
      </div>

      <div className="mt-3">
        {summary ? (
          <p className="text-base leading-7 text-[var(--text)]">{renderInlineMarkdown(summary)}</p>
        ) : (
          <p className="text-sm leading-6 text-[var(--text-muted)]">
            {groundingFailed
              ? "The presenter withheld its narrative because a numeric or entity claim could not be grounded in the returned rows. Inspect the warnings and the table below."
              : "No narrative summary was produced for this answer. The returned rows are shown below."}
          </p>
        )}
      </div>

      {grounding ? (
        <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-[var(--border-muted)]/70 pt-3 text-[11px] text-[var(--text-muted)]">
          <span>
            Checked <strong className="font-semibold text-[var(--text)]">{grounding.numbers_checked}</strong>{" "}
            numeric {grounding.numbers_checked === 1 ? "claim" : "claims"}
          </span>
          <span>
            Checked{" "}
            <strong className="font-semibold text-[var(--text)]">{grounding.entities_checked}</strong>{" "}
            entity {grounding.entities_checked === 1 ? "claim" : "claims"}
          </span>
          {grounding.reason ? <span>Reason: {grounding.reason}</span> : null}
        </div>
      ) : null}
    </section>
  );
}