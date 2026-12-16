"use client";

import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { getAsk, replayAsk, requestPermalink } from "@/lib/api";
import { copyToClipboard } from "@/lib/export";
import {
  extractGuardrailChecks,
  formatLatency,
  humanizeToken,
  shortHash,
} from "@/lib/format";
import type { AskResponse, ReplayResponse } from "@/lib/types";

import DataTable from "./DataTable";

interface ProvenanceDrawerProps {
  response: AskResponse;
  open: boolean;
  onClose: () => void;
  onReloadResponse?: (response: AskResponse) => void;
}

function Section({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
}) {
  return (
    <section className="border-t border-slate-200 px-5 py-5 sm:px-6">
      <div className="mb-3">
        <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
        {subtitle ? <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p> : null}
      </div>
      {children}
    </section>
  );
}

function Chip({ children, tone = "slate" }: { children: ReactNode; tone?: string }) {
  const palette =
    tone === "indigo"
      ? "bg-indigo-50 text-indigo-700 ring-indigo-200"
      : tone === "emerald"
        ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
        : tone === "amber"
          ? "bg-amber-50 text-amber-800 ring-amber-200"
          : "bg-slate-100 text-slate-700 ring-slate-200";
  return (
    <span
      className={`inline-flex max-w-full items-center rounded-md px-2 py-0.5 text-[11px] font-medium ring-1 ${palette}`}
    >
      <span className="truncate">{children}</span>
    </span>
  );
}

function CodeBlock({ value, emptyLabel }: { value: string | null | undefined; emptyLabel: string }) {
  if (!value) {
    return <p className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">{emptyLabel}</p>;
  }
  return (
    <pre className="scrollbar-thin max-h-72 overflow-auto rounded-xl bg-slate-950 p-3.5 text-xs leading-5 text-slate-100">
      <code>{value}</code>
    </pre>
  );
}

function AttemptCard({
  attempt,
}: {
  attempt: AskResponse["attempts"][number];
}) {
  const checks = extractGuardrailChecks(attempt.guardrail_report);
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold text-slate-800">
            Attempt {attempt.attempt_number}
          </span>
          {attempt.failure_class ? (
            <Chip tone="amber">{humanizeToken(attempt.failure_class)}</Chip>
          ) : (
            <Chip tone="emerald">Succeeded</Chip>
          )}
          {attempt.security_event ? <Chip tone="amber">Security event</Chip> : null}
        </div>
        <div className="flex flex-wrap gap-2 text-[11px] text-slate-500">
          <span>LLM {formatLatency(attempt.llm_latency_ms ?? attempt.latency_ms)}</span>
          <span>Exec {formatLatency(attempt.execution_latency_ms)}</span>
          {attempt.prompt_tokens !== null || attempt.completion_tokens !== null ? (
            <span>
              Tokens {attempt.prompt_tokens ?? "—"}/{attempt.completion_tokens ?? "—"}
            </span>
          ) : null}
        </div>
      </div>

      {attempt.sanitized_error ? (
        <p className="mt-2 rounded-lg bg-rose-50 px-2.5 py-2 text-xs text-rose-800 ring-1 ring-rose-200">
          {attempt.sanitized_error}
        </p>
      ) : null}

      <div className="mt-3 space-y-3">
        <div>
          <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
            Raw SQL
          </p>
          <CodeBlock value={attempt.raw_sql} emptyLabel="No raw SQL recorded." />
        </div>
        {attempt.validated_sql && attempt.validated_sql !== attempt.raw_sql ? (
          <div>
            <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              Validated / rewritten SQL
            </p>
            <CodeBlock value={attempt.validated_sql} emptyLabel="Not validated." />
          </div>
        ) : null}
      </div>

      {checks.length > 0 ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-medium text-slate-600">
            Guardrail checks ({checks.length})
          </summary>
          <ul className="mt-2 space-y-1">
            {checks.map((check, index) => (
              <li
                key={`${check.name}-${index}`}
                className="flex flex-wrap items-start gap-1.5 rounded-lg bg-white px-2.5 py-1.5 text-[11px] ring-1 ring-slate-200"
              >
                <span
                  className={`font-semibold ${
                    check.status === "pass"
                      ? "text-emerald-700"
                      : check.status === "fail"
                        ? "text-rose-700"
                        : "text-amber-700"
                  }`}
                >
                  {check.status}
                </span>
                <span className="font-mono text-slate-700">{check.name}</span>
                {check.detail ? <span className="text-slate-500">— {check.detail}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      <p className="mt-3 truncate font-mono text-[10px] text-slate-400" title={attempt.prompt_hash}>
        prompt {shortHash(attempt.prompt_hash, 14)}
        {attempt.sql_fingerprint ? ` · sql ${shortHash(attempt.sql_fingerprint, 14)}` : ""}
      </p>
    </div>
  );
}

function ExplainSummary({ summary }: { summary: Record<string, unknown> | null }) {
  if (!summary) {
    return (
      <p className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
        No EXPLAIN summary was recorded for this request (C0–C2 skip the cost gate).
      </p>
    );
  }

  const primitiveEntries = Object.entries(summary).filter(([, value]) => {
    return (
      value === null ||
      typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean"
    );
  });
  const complexEntries = Object.entries(summary).filter(([, value]) => {
    return !(
      value === null ||
      typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean"
    );
  });

  return (
    <div className="space-y-3">
      {primitiveEntries.length > 0 ? (
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {primitiveEntries.map(([key, value]) => (
            <div
              key={key}
              className="rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-2"
            >
              <dt className="truncate text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                {humanizeToken(key)}
              </dt>
              <dd className="mt-0.5 truncate font-mono text-xs text-slate-800" title={String(value)}>
                {value === null ? "—" : String(value)}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
      {complexEntries.length > 0 ? (
        <div className="space-y-2">
          {complexEntries.map(([key, value]) => (
            <details key={key} className="rounded-lg border border-slate-200 bg-white">
              <summary className="cursor-pointer px-2.5 py-2 text-xs font-medium text-slate-700">
                {humanizeToken(key)}
                {Array.isArray(value) ? ` (${value.length})` : ""}
              </summary>
              <pre className="scrollbar-thin max-h-56 overflow-auto border-t border-slate-200 bg-slate-950 p-2.5 text-[11px] leading-4 text-slate-100">
                {JSON.stringify(value, null, 2)}
              </pre>
            </details>
          ))}
        </div>
      ) : null}
      <details>
        <summary className="cursor-pointer text-xs font-medium text-slate-500">
          Raw EXPLAIN summary JSON
        </summary>
        <pre className="scrollbar-thin mt-2 max-h-72 overflow-auto rounded-xl bg-slate-950 p-3 text-[11px] leading-5 text-slate-100">
          {JSON.stringify(summary, null, 2)}
        </pre>
      </details>
    </div>
  );
}

function ReplayResultCard({ result }: { result: ReplayResponse }) {
  const groundingPassed = result.grounding?.passed === true;
  return (
    <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ${
              result.replayed
                ? "bg-emerald-100 text-emerald-800 ring-emerald-300"
                : "bg-amber-100 text-amber-800 ring-amber-300"
            }`}
          >
            {result.replayed ? "Replayed without LLM" : "Replay not executed"}
          </span>
          <span className="text-xs text-slate-600">{result.reason}</span>
        </div>
        {result.schema_fingerprint_matches === false ? (
          <Chip tone="amber">Schema fingerprint changed</Chip>
        ) : result.schema_fingerprint_matches === true ? (
          <Chip tone="emerald">Schema fingerprint matches</Chip>
        ) : null}
      </div>

      {result.error ? (
        <p className="mt-2 rounded-lg bg-rose-50 px-2.5 py-2 text-xs text-rose-800 ring-1 ring-rose-200">
          {result.error}
        </p>
      ) : null}

      {result.replayed ? (
        <>
          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-600">
            <span>
              <strong className="font-semibold text-slate-800">{result.row_count}</strong> rows
              {result.truncated ? " (truncated)" : ""}
            </span>
            <span>Execution {formatLatency(result.execution_latency_ms)}</span>
            {result.grounding ? (
              <span className={groundingPassed ? "text-emerald-700" : "text-amber-800"}>
                {groundingPassed ? "Grounded summary" : "Summary withheld"}
              </span>
            ) : null}
          </div>
          {result.summary ? (
            <p className="mt-2 text-sm leading-6 text-slate-800">{result.summary}</p>
          ) : null}
          {result.warnings.length > 0 ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {result.warnings.map((warning) => (
                <Chip key={warning} tone="amber">
                  {warning}
                </Chip>
              ))}
            </div>
          ) : null}
          {result.columns.length > 0 ? (
            <div className="mt-3">
              <DataTable
                columns={result.columns}
                rows={result.rows}
                truncated={result.truncated}
                rowCount={result.row_count}
                exportName="themisql-replay"
                compact
              />
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

export default function ProvenanceDrawer({
  response,
  open,
  onClose,
  onReloadResponse,
}: ProvenanceDrawerProps) {
  const [replaying, setReplaying] = useState(false);
  const [replayResult, setReplayResult] = useState<ReplayResponse | null>(null);
  const [replayError, setReplayError] = useState<string | null>(null);
  const [reloading, setReloading] = useState(false);
  const [reloadMessage, setReloadMessage] = useState<string | null>(null);
  const [copied, setCopied] = useState<"link" | "sql" | null>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCloseRef.current();
      }
    };
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  if (!open) {
    return null;
  }

  const provenance = response.provenance;
  const bindings = provenance?.metric_bindings ?? null;
  const validatedSql = provenance?.validated_sql ?? response.sql;
  const checks = extractGuardrailChecks(provenance?.guardrail_report ?? null);
  const rewrites = provenance?.guardrail_report?.rewrites;
  const requestId = response.request_id;

  const handleCopy = async (kind: "link" | "sql", text: string | null) => {
    if (!text) {
      return;
    }
    const success = await copyToClipboard(text);
    if (success) {
      setCopied(kind);
      window.setTimeout(() => setCopied((current) => (current === kind ? null : current)), 1800);
    }
  };

  const handleReplay = async () => {
    if (!requestId || replaying) {
      return;
    }
    setReplaying(true);
    setReplayError(null);
    setReplayResult(null);
    try {
      const result = await replayAsk(requestId);
      setReplayResult(result);
    } catch (error) {
      setReplayError(error instanceof Error ? error.message : "Replay request failed.");
    } finally {
      setReplaying(false);
    }
  };

  const handleReloadPersisted = async () => {
    if (!requestId || reloading) {
      return;
    }
    setReloading(true);
    setReloadMessage(null);
    try {
      const latest = await getAsk(requestId);
      onReloadResponse?.(latest);
      setReloadMessage(
        `Loaded persisted payload GET /ask/${requestId}${latest.summary ? "" : " (table-only/legacy)"}.`,
      );
    } catch (error) {
      setReloadMessage(
        error instanceof Error ? `Persisted reload failed: ${error.message}` : "Persisted reload failed.",
      );
    } finally {
      setReloading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="presentation">
      <button
        type="button"
        aria-label="Close provenance drawer"
        onClick={onClose}
        className="fixed inset-0 bg-slate-950/45 backdrop-blur-[2px]"
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Provenance and replay"
        className="relative z-10 flex h-full w-full max-w-2xl flex-col bg-white shadow-2xl"
      >
        <header className="shrink-0 border-b border-slate-200 bg-white px-5 py-4 sm:px-6">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-indigo-600">
                Provenance &amp; replay
              </p>
              <h2 className="mt-1 truncate text-base font-semibold text-slate-900">
                {response.question}
              </h2>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-slate-200 text-slate-500 transition hover:bg-slate-100 hover:text-slate-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4" aria-hidden="true">
                <path d="m6 6 12 12M18 6 6 18" />
              </svg>
            </button>
          </div>

          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={handleReplay}
              disabled={!requestId || replaying}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white shadow-sm transition hover:bg-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 disabled:opacity-50"
            >
              {replaying ? (
                <span className="h-3 w-3 animate-spin rounded-full border-2 border-white/40 border-t-white" />
              ) : (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="h-3.5 w-3.5" aria-hidden="true">
                  <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
                  <path d="M3 3v5h5" />
                </svg>
              )}
              Replay Without LLM
            </button>
            <button
              type="button"
              onClick={() => handleCopy("link", requestId ? requestPermalink(requestId) : null)}
              disabled={!requestId}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-indigo-300 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50"
            >
              {copied === "link" ? "Permalink copied" : "Copy permalink"}
            </button>
            <button
              type="button"
              onClick={handleReloadPersisted}
              disabled={!requestId || reloading}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-indigo-300 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50"
            >
              {reloading ? "Loading…" : "Load persisted answer"}
            </button>
            <button
              type="button"
              onClick={() => handleCopy("sql", validatedSql)}
              disabled={!validatedSql}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-indigo-300 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50"
            >
              {copied === "sql" ? "SQL copied" : "Copy SQL"}
            </button>
          </div>
          {reloadMessage ? (
            <p className="mt-2 text-[11px] text-slate-500">{reloadMessage}</p>
          ) : null}
        </header>

        <div className="scrollbar-thin flex-1 overflow-y-auto">
          <Section title="Request metadata">
            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              {[
                ["Config", provenance?.config ?? "—"],
                ["Model", provenance?.model ?? "—"],
                ["Schema mode", provenance?.schema_mode ?? "—"],
                ["Latency", formatLatency(response.latency_ms)],
                ["LLM latency", formatLatency(response.llm_latency_ms)],
                ["Execution latency", formatLatency(response.execution_latency_ms)],
                ["Attempts used", String(provenance?.attempts_used ?? response.attempts.length)],
                ["Statement timeout", provenance?.statement_timeout ?? "—"],
                ["Max rows", String(provenance?.max_rows ?? "—")],
              ].map(([label, value]) => (
                <div
                  key={label}
                  className="rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-2"
                >
                  <dt className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                    {label}
                  </dt>
                  <dd className="mt-0.5 truncate text-xs font-medium text-slate-800" title={value}>
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
            <p className="mt-2 break-all font-mono text-[10px] text-slate-400">
              request {requestId ?? "—"} · schema {shortHash(provenance?.schema_fingerprint, 12)} ·
              prompt {shortHash(provenance?.prompt_hash, 12)}
            </p>
          </Section>

          {replaying || replayResult || replayError ? (
            <Section
              title="Replay result"
              subtitle="Reuses the stored validated SQL; no LLM call is made."
            >
              {replaying ? (
                <div className="flex items-center gap-2 rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-xs text-indigo-800">
                  <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-indigo-200 border-t-indigo-600" />
                  Revalidating and executing stored SQL…
                </div>
              ) : replayError ? (
                <p className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
                  {replayError}
                </p>
              ) : replayResult ? (
                <ReplayResultCard result={replayResult} />
              ) : null}
            </Section>
          ) : null}

          <Section
            title="Validated SQL"
            subtitle="AST-serialized and LIMIT-rewritten; the stored string is revalidated on replay."
          >
            <CodeBlock value={validatedSql} emptyLabel="No validated SQL reached this stage." />
            {provenance?.tables_used.length ? (
              <div className="mt-3 flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-semibold text-slate-500">Tables:</span>
                {provenance.tables_used.map((table) => (
                  <Chip key={table} tone="indigo">
                    {table}
                  </Chip>
                ))}
              </div>
            ) : null}
          </Section>

          <Section
            title="Semantic glossary bindings"
            subtitle="Matched metric definitions, canonical filters and exclusions used in prompts/conformance."
          >
            {bindings ? (
              <div className="space-y-4">
                {bindings.metrics.length > 0 ? (
                  <div className="space-y-2.5">
                    {bindings.metrics.map((metric) => (
                      <article
                        key={metric.id}
                        className="rounded-xl border border-slate-200 bg-slate-50/60 p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <h4 className="text-sm font-semibold text-slate-900">{metric.name}</h4>
                            <p className="font-mono text-[10px] text-slate-500">{metric.id}</p>
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            <Chip tone="indigo">matched: {metric.matched_term}</Chip>
                            <Chip>{metric.match_type}</Chip>
                            <Chip tone={metric.status === "certified" ? "emerald" : "amber"}>
                              {metric.status}
                            </Chip>
                          </div>
                        </div>
                        <p className="mt-2 text-xs leading-5 text-slate-600">{metric.description}</p>
                        <div className="mt-2 space-y-2">
                          <div>
                            <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                              Expression · grain {metric.grain}
                            </p>
                            <code className="mt-1 block overflow-x-auto rounded-lg bg-slate-950 px-2.5 py-1.5 text-[11px] text-slate-100">
                              {metric.expression}
                            </code>
                          </div>
                          {metric.canonical_filters.length > 0 ? (
                            <div>
                              <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                                Canonical filters
                              </p>
                              <div className="flex flex-wrap gap-1.5">
                                {metric.canonical_filters.map((filter) => (
                                  <Chip key={filter} tone="amber">
                                    {filter}
                                  </Chip>
                                ))}
                              </div>
                            </div>
                          ) : null}
                          {metric.allowed_dimensions.length > 0 ? (
                            <div>
                              <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                                Allowed dimensions
                              </p>
                              <div className="flex flex-wrap gap-1.5">
                                {metric.allowed_dimensions.map((dimension) => (
                                  <Chip key={dimension}>{dimension}</Chip>
                                ))}
                              </div>
                            </div>
                          ) : null}
                          {metric.caveats ? (
                            <p className="rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 ring-1 ring-amber-200">
                              Caveat: {metric.caveats}
                            </p>
                          ) : null}
                        </div>
                      </article>
                    ))}
                  </div>
                ) : (
                  <p className="rounded-lg bg-slate-50 p-2.5 text-xs text-slate-500">
                    No certified metrics were bound to this question.
                  </p>
                )}

                {bindings.entities.length > 0 ? (
                  <div>
                    <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      Matched entities
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {bindings.entities.map((entity, index) => (
                        <Chip key={`${entity.entity_type}-${entity.name}-${index}`}>
                          {entity.entity_type}: {entity.canonical_name} ({entity.match_type})
                        </Chip>
                      ))}
                    </div>
                  </div>
                ) : null}

                {bindings.required_filters.length > 0 ? (
                  <div>
                    <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      Required filters
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {bindings.required_filters.map((filter) => (
                        <Chip key={filter} tone="amber">
                          {filter}
                        </Chip>
                      ))}
                    </div>
                  </div>
                ) : null}

                {bindings.default_exclusions.length > 0 ? (
                  <div>
                    <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      Default exclusions
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {bindings.default_exclusions.map((exclusion) => (
                        <Chip key={exclusion} tone="amber">
                          {exclusion}
                        </Chip>
                      ))}
                    </div>
                  </div>
                ) : null}

                {bindings.ambiguities.length > 0 ? (
                  <div>
                    <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                      Ambiguities
                    </p>
                    <ul className="space-y-1.5">
                      {bindings.ambiguities.map((ambiguity, index) => (
                        <li
                          key={`${ambiguity.term}-${index}`}
                          className="rounded-lg bg-amber-50 px-2.5 py-2 text-xs text-amber-900 ring-1 ring-amber-200"
                        >
                          <strong>{ambiguity.term}</strong>: {ambiguity.candidates.join(", ")}
                          {ambiguity.reason ? ` — ${ambiguity.reason}` : ""}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {bindings.top_k_examples.length > 0 ? (
                  <details>
                    <summary className="cursor-pointer text-xs font-medium text-slate-600">
                      Retrieved examples ({bindings.top_k_examples.length})
                    </summary>
                    <ul className="mt-2 space-y-2">
                      {bindings.top_k_examples.map((example) => (
                        <li
                          key={example.id}
                          className="rounded-lg border border-slate-200 bg-white p-2.5"
                        >
                          <p className="text-xs font-medium text-slate-800">{example.question}</p>
                          <p className="mt-1 font-mono text-[10px] text-slate-500">
                            {example.id} · {example.difficulty}
                          </p>
                          <pre className="scrollbar-thin mt-1.5 max-h-40 overflow-auto rounded-lg bg-slate-950 p-2 text-[11px] text-slate-100">
                            {example.sql}
                          </pre>
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null}
              </div>
            ) : (
              <p className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
                No glossary bindings were recorded. C0/C1 runs do not enable the glossary.
              </p>
            )}
          </Section>

          <Section
            title="EXPLAIN summary"
            subtitle="Plan metadata from the read-only cost gate (never EXPLAIN ANALYZE)."
          >
            <ExplainSummary summary={provenance?.explain_summary ?? null} />
          </Section>

          <Section
            title="Guardrail report"
            subtitle="Pure AST validation checks for the final SQL."
          >
            {provenance?.guardrail_report ? (
              <div className="space-y-2">
                {checks.length > 0 ? (
                  <ul className="space-y-1">
                    {checks.map((check, index) => (
                      <li
                        key={`${check.name}-${index}`}
                        className="flex flex-wrap items-start gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-2 text-xs"
                      >
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                            check.status === "pass"
                              ? "bg-emerald-100 text-emerald-700"
                              : check.status === "fail"
                                ? "bg-rose-100 text-rose-700"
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
                ) : (
                  <p className="text-xs text-slate-500">Guardrail report contains no checks.</p>
                )}
                {Array.isArray(rewrites) && rewrites.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] font-semibold text-slate-500">Rewrites:</span>
                    {rewrites.map((rewrite, index) => (
                      <Chip key={index}>{String(rewrite)}</Chip>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : (
              <p className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
                No guardrail report was recorded for this request.
              </p>
            )}
          </Section>

          <Section
            title="Attempt ledger"
            subtitle="Sanitized generation attempts, guardrail outcomes and repair history."
          >
            {response.attempts.length > 0 ? (
              <div className="space-y-3">
                {response.attempts.map((attempt) => (
                  <AttemptCard key={attempt.attempt_number} attempt={attempt} />
                ))}
              </div>
            ) : (
              <p className="rounded-xl bg-slate-50 p-3 text-xs text-slate-500">
                No generation attempts were recorded.
              </p>
            )}
          </Section>

          <Section title="Grounding, assumptions & warnings">
            <div className="space-y-3">
              {response.grounding ? (
                <div
                  className={`rounded-xl p-3 text-xs ring-1 ${
                    response.grounding.passed
                      ? "bg-emerald-50 text-emerald-900 ring-emerald-200"
                      : "bg-amber-50 text-amber-900 ring-amber-200"
                  }`}
                >
                  <p className="font-semibold">
                    {response.grounding.passed ? "Grounded" : "Grounding failed"}
                    {" · "}
                    {response.grounding.numbers_checked} numeric,{" "}
                    {response.grounding.entities_checked} entity claims checked
                  </p>
                  {response.grounding.reason ? (
                    <p className="mt-1">{response.grounding.reason}</p>
                  ) : null}
                  {response.grounding.issues.length > 0 ? (
                    <ul className="mt-2 list-disc space-y-1 pl-4">
                      {response.grounding.issues.map((issue, index) => (
                        <li key={`${issue.kind}-${issue.claim}-${index}`}>
                          <span className="font-semibold">[{issue.kind}] {issue.claim}</span> —{" "}
                          {issue.message}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              ) : null}

              {provenance?.assumptions.length ? (
                <div>
                  <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    Assumptions
                  </p>
                  <ul className="list-disc space-y-1 pl-4 text-xs text-slate-600">
                    {provenance.assumptions.map((assumption) => (
                      <li key={assumption}>{assumption}</li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {(response.warnings.length > 0 || (provenance?.warnings.length ?? 0) > 0) ? (
                <div>
                  <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    Warnings
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {[...new Set([...response.warnings, ...(provenance?.warnings ?? [])])].map(
                      (warning) => (
                        <Chip key={warning} tone="amber">
                          {warning}
                        </Chip>
                      ),
                    )}
                  </div>
                </div>
              ) : null}

              <p className="text-[11px] text-slate-400">
                {provenance?.executor_safety ?? "ast_guardrail_validated_readonly"} · rows encoded
                as {provenance?.row_encoding ?? "json"} · model host{" "}
                {provenance?.base_url_host ?? "—"}
              </p>
            </div>
          </Section>
        </div>
      </aside>
    </div>
  );
}
