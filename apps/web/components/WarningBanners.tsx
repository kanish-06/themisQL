"use client";

import { warningLabel } from "@/lib/format";
import type { GroundingResponse } from "@/lib/types";

interface WarningBannersProps {
  warnings: string[];
  terminalState: string | null;
  grounding: GroundingResponse | null;
}

export default function WarningBanners({
  warnings,
  terminalState,
  grounding,
}: WarningBannersProps) {
  const groundingFailed =
    terminalState === "DONE_WITH_WARNINGS" ||
    terminalState === "done_with_warnings" ||
    warnings.includes("summary_grounding_failed") ||
    grounding?.passed === false;

  if (warnings.length === 0 && !groundingFailed) {
    return null;
  }

  const groundingCode = "summary_grounding_failed";
  const otherWarnings = warnings.filter((warning) => warning !== groundingCode);
  const showGrounding = warnings.includes(groundingCode) || grounding?.passed === false;

  return (
    <section className="space-y-3" aria-label="Answer warnings">
      {terminalState === "DONE_WITH_WARNINGS" || terminalState === "done_with_warnings" ? (
        <div className="flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-900">
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            className="h-4 w-4 shrink-0"
            aria-hidden="true"
          >
            <path d="M12 9v4m0 4h.01M10.3 4.2 2.8 17.5A1.5 1.5 0 0 0 4.1 20h15.8a1.5 1.5 0 0 0 1.3-2.5L13.7 4.2a1.5 1.5 0 0 0-2.6 0Z" />
          </svg>
          Pipeline completed with warnings: DONE_WITH_WARNINGS
        </div>
      ) : null}

      {showGrounding ? (
        <div className="rounded-xl border border-amber-300 bg-amber-50 p-3.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-md bg-amber-200/80 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-900">
              summary_grounding_failed
            </span>
            <p className="text-sm font-semibold text-amber-900">
              {warningLabel(groundingCode)}
            </p>
          </div>
          <p className="mt-1 text-xs leading-5 text-amber-800">
            {grounding?.reason
              ? grounding.reason
              : "An ungrounded numeric or entity claim was detected, so the narrative summary was dropped and the result degraded to table-only."}
          </p>
          {grounding && grounding.issues.length > 0 ? (
            <ul className="mt-2 space-y-1.5">
              {grounding.issues.map((issue, index) => (
                <li
                  key={`${issue.kind}-${issue.claim}-${index}`}
                  className="rounded-lg bg-white/70 px-2.5 py-2 text-xs text-amber-950 ring-1 ring-amber-200"
                >
                  <span className="mr-1.5 rounded bg-amber-100 px-1 py-0.5 font-mono text-[10px] uppercase text-amber-800">
                    {issue.kind}
                  </span>
                  <span className="font-semibold">“{issue.claim}”</span>
                  <span className="text-amber-800"> — {issue.message}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {otherWarnings.length > 0 ? (
        <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-3.5">
          <p className="text-xs font-semibold uppercase tracking-wide text-amber-900">
            Structured warnings
          </p>
          <ul className="mt-2 flex flex-wrap gap-2">
            {otherWarnings.map((warning) => (
              <li
                key={warning}
                className="inline-flex max-w-full items-center gap-1.5 rounded-lg bg-white px-2.5 py-1.5 text-xs text-amber-900 ring-1 ring-amber-200"
              >
                <span className="rounded bg-amber-100 px-1 py-0.5 font-mono text-[10px] text-amber-800">
                  {warning}
                </span>
                <span className="truncate">{warningLabel(warning)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
