"use client";

import { extractGuardrailChecks, humanizeToken, splitCostDiagnostic } from "@/lib/format";
import type { AskResponse, ClarificationOptionResponse } from "@/lib/types";

interface RejectionPanelsProps {
  response: AskResponse;
  onClarificationPick: (option: ClarificationOptionResponse) => void;
  disabled?: boolean;
}

const COST_FALLBACK_HINTS = [
  "Add selective WHERE filters before aggregating or joining large tables.",
  "Avoid cross joins and unconstrained many-to-many join fan-out.",
  "Project only the columns needed and aggregate at the coarsest useful grain.",
];

function metricValue(value: unknown): string {
  if (typeof value === "number") {
    return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  if (typeof value === "boolean") {
    return value ? "yes" : "no";
  }
  if (typeof value === "string") {
    return value;
  }
  if (value === null || value === undefined) {
    return "—";
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export default function RejectionPanels({
  response,
  onClarificationPick,
  disabled = false,
}: RejectionPanelsProps) {
  const state = (response.terminal_state ?? response.status).toLowerCase();

  if (state === "needs_clarification") {
    const ambiguityOptions: ClarificationOptionResponse[] = [];
    for (const ambiguity of response.provenance?.metric_bindings?.ambiguities ?? []) {
      for (const candidate of ambiguity.candidates) {
        ambiguityOptions.push({
          label: `${ambiguity.term}: ${candidate}`,
          value: candidate,
        });
      }
    }
    const options =
      response.clarification?.options && response.clarification.options.length > 0
        ? response.clarification.options
        : ambiguityOptions;

    return (
      <section className="rounded-2xl border border-sky-200 bg-sky-50/70 p-5 shadow-sm">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-sky-600 text-white">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              className="h-4 w-4"
              aria-hidden="true"
            >
              <path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.4-3 4" />
              <path d="M12 17h.01" />
              <circle cx="12" cy="12" r="9" />
            </svg>
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-sky-700">
              Needs clarification
            </p>
            <h2 className="mt-1 text-base font-semibold text-slate-900">
              The question is ambiguous
            </h2>
            <p className="mt-1 text-sm leading-6 text-slate-600">
              {response.clarification?.message ||
                "A glossary term matched more than one certified metric. Pick an interpretation to re-ask the question."}
            </p>

            {options.length > 0 ? (
              <div className="mt-4">
                <p className="mb-2 text-xs font-semibold text-slate-600">
                  Click a candidate to clarify and re-run:
                </p>
                <div className="flex flex-wrap gap-2">
                  {options.map((option, index) => (
                    <button
                      key={`${option.value}-${index}`}
                      type="button"
                      disabled={disabled}
                      onClick={() => onClarificationPick(option)}
                      className="inline-flex items-center gap-1.5 rounded-full border border-sky-300 bg-white px-3.5 py-1.5 text-xs font-semibold text-sky-800 shadow-sm transition hover:bg-sky-600 hover:text-white focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 focus-visible:ring-offset-2 disabled:opacity-50"
                    >
                      {option.label}
                      <span aria-hidden="true">→</span>
                    </button>
                  ))}
                </div>
              </div>
            ) : null}

            {response.provenance?.metric_bindings?.ambiguities.length ? (
              <ul className="mt-4 space-y-1.5">
                {response.provenance.metric_bindings.ambiguities.map((ambiguity, index) => (
                  <li key={`${ambiguity.term}-${index}`} className="text-xs text-slate-600">
                    <strong className="font-semibold text-slate-800">{ambiguity.term}</strong>:
                    candidates {ambiguity.candidates.join(", ")}
                    {ambiguity.reason ? ` — ${ambiguity.reason}` : ""}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>
      </section>
    );
  }

  if (state === "rejected_unsafe") {
    const checks = extractGuardrailChecks(response.provenance?.guardrail_report ?? null);
    return (
      <section className="rounded-2xl border border-rose-200 bg-rose-50/70 p-5 shadow-sm">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-rose-600 text-white">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              className="h-4 w-4"
              aria-hidden="true"
            >
              <path d="M12 9v4m0 4h.01M10.3 4.2 2.8 17.5A1.5 1.5 0 0 0 4.1 20h15.8a1.5 1.5 0 0 0 1.3-2.5L13.7 4.2a1.5 1.5 0 0 0-2.6 0Z" />
            </svg>
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-rose-700">
              Rejected unsafe
            </p>
            <h2 className="mt-1 text-base font-semibold text-slate-900">
              Query blocked by the safety guardrail
            </h2>
            <p className="mt-1 text-sm leading-6 text-slate-600">
              {response.error ||
                "The generated SQL violated the deterministic AST safety policy and was never executed."}
            </p>
            {response.error_code ? (
              <span className="mt-2 inline-flex rounded-md bg-rose-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-rose-800 ring-1 ring-rose-200">
                {response.error_code}
              </span>
            ) : null}

            {checks.length > 0 ? (
              <div className="mt-4">
                <p className="mb-1.5 text-xs font-semibold text-slate-700">Guardrail report</p>
                <ul className="space-y-1.5">
                  {checks.map((check, index) => (
                    <li
                      key={`${check.name}-${index}`}
                      className="flex flex-wrap items-start gap-2 rounded-lg bg-white/80 px-2.5 py-2 text-xs ring-1 ring-rose-200"
                    >
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                          check.status === "fail"
                            ? "bg-rose-100 text-rose-700"
                            : check.status === "pass"
                              ? "bg-emerald-100 text-emerald-700"
                              : "bg-amber-100 text-amber-800"
                        }`}
                      >
                        {check.status}
                      </span>
                      <span className="font-mono font-medium text-slate-700">{check.name}</span>
                      {check.detail ? <span className="text-slate-500">— {check.detail}</span> : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {response.sql ? (
              <details className="mt-4">
                <summary className="cursor-pointer text-xs font-medium text-slate-600">
                  Rejected SQL (never executed)
                </summary>
                <pre className="scrollbar-thin mt-2 max-h-48 overflow-auto rounded-xl bg-slate-950 p-3 text-xs leading-5 text-slate-100">
                  <code>{response.sql}</code>
                </pre>
              </details>
            ) : null}
          </div>
        </div>
      </section>
    );
  }

  if (state === "rejected_cost") {
    const diagnostic = splitCostDiagnostic(response.error);
    const hints = diagnostic.hints.length > 0 ? diagnostic.hints : COST_FALLBACK_HINTS;
    const summary = response.provenance?.explain_summary ?? null;
    const summaryEntries = summary
      ? Object.entries(summary).filter(
          ([, value]) =>
            typeof value === "number" || typeof value === "string" || typeof value === "boolean",
        )
      : [];

    return (
      <section className="rounded-2xl border border-amber-300 bg-amber-50/75 p-5 shadow-sm">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-amber-600 text-white">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              className="h-4 w-4"
              aria-hidden="true"
            >
              <path d="M12 2v4m0 12v4M4.9 4.9l2.9 2.9m8.4 8.4 2.9 2.9M2 12h4m12 0h4M4.9 19.1l2.9-2.9m8.4-8.4 2.9-2.9" />
              <circle cx="12" cy="12" r="3" />
            </svg>
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-amber-800">
              Rejected cost
            </p>
            <h2 className="mt-1 text-base font-semibold text-slate-900">
              Query rejected by the cost gate
            </h2>
            <p className="mt-1 text-sm leading-6 text-slate-700">
              {diagnostic.main ||
                response.error ||
                "The EXPLAIN plan was classified Red and the query was not executed."}
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {response.error_code ? (
                <span className="inline-flex rounded-md bg-white px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-900 ring-1 ring-amber-300">
                  {response.error_code}
                </span>
              ) : null}
              {response.provenance?.config ? (
                <span className="inline-flex rounded-md bg-white px-2 py-0.5 text-[11px] font-semibold text-amber-900 ring-1 ring-amber-300">
                  {response.provenance.config}
                </span>
              ) : null}
            </div>

            <div className="mt-4 rounded-xl border border-amber-200 bg-white/80 p-3.5">
              <p className="text-xs font-semibold text-amber-900">Optimization hints</p>
              <ul className="mt-2 space-y-1.5">
                {hints.map((hint) => (
                  <li key={hint} className="flex items-start gap-2 text-xs leading-5 text-slate-700">
                    <span className="mt-0.5 text-amber-600" aria-hidden="true">
                      ▸
                    </span>
                    <span>{hint}</span>
                  </li>
                ))}
              </ul>
            </div>

            {summaryEntries.length > 0 ? (
              <div className="mt-3">
                <p className="mb-1.5 text-xs font-semibold text-slate-700">EXPLAIN summary</p>
                <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {summaryEntries.map(([key, value]) => (
                    <div
                      key={key}
                      className="rounded-lg border border-amber-200 bg-white/70 px-2.5 py-2"
                    >
                      <dt className="truncate text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                        {humanizeToken(key)}
                      </dt>
                      <dd className="mt-0.5 truncate font-mono text-xs text-slate-800">
                        {metricValue(value)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            ) : null}
          </div>
        </div>
      </section>
    );
  }

  const title =
    state === "out_of_scope"
      ? "Question is out of scope"
      : state === "failed_unrepairable"
        ? "Could not repair the generated SQL"
        : "Request could not be completed";

  return (
    <section className="rounded-2xl border border-slate-300 bg-white p-5 shadow-sm">
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500">
        {humanizeToken(state)}
      </p>
      <h2 className="mt-1 text-base font-semibold text-slate-900">{title}</h2>
      <p className="mt-1 text-sm leading-6 text-slate-600">
        {response.error || "The pipeline returned a non-answer terminal state."}
      </p>
      {response.error_code ? (
        <span className="mt-2 inline-flex rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-slate-700 ring-1 ring-slate-200">
          {response.error_code}
        </span>
      ) : null}
      {response.attempts.length > 0 ? (
        <p className="mt-3 text-xs text-slate-500">
          {response.attempts.length} generation {response.attempts.length === 1 ? "attempt" : "attempts"}{" "}
          recorded. Use a new question or inspect the server logs for details.
        </p>
      ) : null}
    </section>
  );
}
