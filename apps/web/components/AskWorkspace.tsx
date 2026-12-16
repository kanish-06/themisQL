"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { API_BASE_URL, ApiError, getAsk } from "@/lib/api";
import { streamAsk } from "@/lib/sse";
import type {
  AskResponse,
  ClarificationOptionResponse,
  ConfigMode,
  StreamTransitionEvent,
} from "@/lib/types";

import ConfigSelector from "./ConfigSelector";
import ExamplePrompts from "./ExamplePrompts";
import PipelineTimeline from "./PipelineTimeline";
import RejectionPanels from "./RejectionPanels";
import ResultsPanel from "./ResultsPanel";

interface ErrorState {
  code?: string;
  message: string;
}

function toErrorState(error: unknown): ErrorState {
  if (error instanceof ApiError) {
    return { code: error.code, message: error.message };
  }
  if (error instanceof Error) {
    return { message: error.message };
  }
  return { message: "Something went wrong while contacting the API." };
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export default function AskWorkspace() {
  const [question, setQuestion] = useState("");
  const [config, setConfig] = useState<ConfigMode>("c2");
  const [events, setEvents] = useState<StreamTransitionEvent[]>([]);
  const [response, setResponse] = useState<AskResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ErrorState | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const updateUrl = useCallback((requestId: string | null) => {
    if (typeof window === "undefined") {
      return;
    }
    const url = new URL(window.location.href);
    if (requestId) {
      url.searchParams.set("request_id", requestId);
    } else {
      url.searchParams.delete("request_id");
    }
    window.history.replaceState({}, "", url.toString());
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const requestId = new URLSearchParams(window.location.search).get("request_id");
    if (!requestId) {
      return;
    }
    const controller = new AbortController();
    abortRef.current?.abort();
    abortRef.current = controller;
    getAsk(requestId, controller.signal)
      .then((restored) => {
        setResponse(restored);
        setQuestion(restored.question);
        setEvents(restored.events.map((event) => ({ ...event })));
        setError(null);
      })
      .catch((restoreError: unknown) => {
        if (!isAbortError(restoreError)) {
          setError(toErrorState(restoreError));
        }
      })
      .finally(() => {
        if (abortRef.current === controller) {
          abortRef.current = null;
        }
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  const runQuestion = useCallback(
    async (override?: string) => {
      const trimmed = (override ?? question).trim();
      if (!trimmed || loading) {
        return;
      }

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      setLoading(true);
      setError(null);
      setResponse(null);
      setEvents([]);
      updateUrl(null);

      let streamError = false;
      try {
        const result = await streamAsk({
          question: trimmed,
          config,
          signal: controller.signal,
          onTransition: (event) => {
            setEvents((previous) => {
              if (previous.some((item) => item.seq === event.seq)) {
                return previous;
              }
              return [...previous, event].sort((left, right) => left.seq - right.seq);
            });
          },
          onResult: (payload) => {
            setResponse(payload);
            if (payload.events.length > 0) {
              setEvents(payload.events.map((event) => ({ ...event })));
            }
            updateUrl(payload.request_id);
          },
          onError: (streamFailure) => {
            streamError = true;
            setError({ code: streamFailure.code, message: streamFailure.message });
          },
        });

        if (!result.receivedResult && !result.receivedError && !streamError) {
          if (!controller.signal.aborted) {
            setError({
              code: "empty_stream",
              message: "The streaming response ended before a result was returned.",
            });
          }
        }
      } catch (runError) {
        if (!isAbortError(runError)) {
          setError(toErrorState(runError));
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
        if (abortRef.current === controller) {
          abortRef.current = null;
        }
      }
    },
    [config, loading, question, updateUrl],
  );

  const handleSelectExample = (prompt: string) => {
    setQuestion(prompt);
    textareaRef.current?.focus();
  };

  const handleReloadResponse = (latest: AskResponse) => {
    setResponse(latest);
    setQuestion(latest.question);
    if (latest.events.length > 0) {
      setEvents(latest.events.map((event) => ({ ...event })));
    }
    setError(null);
  };

  const handleClarificationPick = (option: ClarificationOptionResponse) => {
    const baseQuestion = (response?.question ?? question).trim();
    const clarified = `${baseQuestion} — use ${option.label}`;
    setQuestion(clarified);
    void runQuestion(clarified);
  };

  const terminalState = response?.terminal_state ?? null;
  const showTimeline = loading || events.length > 0 || response !== null;

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <div className="flex items-center gap-3">
            <span className="flex h-11 w-11 items-center justify-center rounded-2xl bg-slate-900 text-white shadow-lg shadow-indigo-900/15">
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                className="h-6 w-6"
                aria-hidden="true"
              >
                <path d="M12 3v18M5 7h14M7 7l-3 6a3.5 3.5 0 0 0 6 0L7 7Zm10 0-3 6a3.5 3.5 0 0 0 6 0l-3-6ZM8 21h8" />
              </svg>
            </span>
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-[0.22em] text-indigo-600">
                themisQL
              </p>
              <h1 className="text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">
                Ask your data. See the proof.
              </h1>
            </div>
          </div>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-slate-600">
            Plain-English analytics over the seeded warehouse with validated read-only SQL,
            grounded summaries, semantic glossary bindings and one-click replay without the LLM.
          </p>
        </div>
        <div className="rounded-xl border border-white/70 bg-white/70 px-3 py-2 text-[11px] text-slate-500 shadow-sm backdrop-blur">
          <p className="font-semibold uppercase tracking-wide text-slate-400">API endpoint</p>
          <p className="mt-0.5 font-mono text-slate-700">{API_BASE_URL}</p>
        </div>
      </header>

      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void runQuestion();
          }}
        >
          <div className="flex items-center justify-between gap-3">
            <label htmlFor="question" className="text-sm font-semibold text-slate-900">
              Ask a question about your data
            </label>
            <span className="text-[11px] text-slate-400">{question.length}/4000</span>
          </div>
          <textarea
            ref={textareaRef}
            id="question"
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                void runQuestion();
              }
            }}
            rows={3}
            maxLength={4000}
            disabled={loading}
            placeholder="e.g. What was net revenue by month in 2024?"
            className="mt-2 w-full resize-y rounded-xl border border-slate-300 bg-slate-50/60 px-3.5 py-3 text-sm leading-6 text-slate-900 shadow-inner outline-none transition placeholder:text-slate-400 focus:border-indigo-400 focus:bg-white focus:ring-2 focus:ring-indigo-100 disabled:opacity-60"
          />

          <div className="mt-4 flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
            <div className="min-w-0 flex-1">
              <ConfigSelector value={config} onChange={setConfig} disabled={loading} />
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  abortRef.current?.abort();
                  setLoading(false);
                  setQuestion("");
                  setResponse(null);
                  setEvents([]);
                  setError(null);
                  updateUrl(null);
                  textareaRef.current?.focus();
                }}
                disabled={loading && !question}
                className="rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-sm font-medium text-slate-600 transition hover:border-slate-300 hover:bg-slate-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:opacity-50"
              >
                Clear
              </button>
              <button
                type="submit"
                disabled={loading || question.trim().length === 0}
                className="inline-flex min-w-[150px] items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm shadow-indigo-600/20 transition hover:bg-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 disabled:opacity-50"
              >
                {loading ? (
                  <>
                    <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white" />
                    Running…
                  </>
                ) : (
                  <>
                    Ask themisQL
                    <span className="text-indigo-200" aria-hidden="true">
                      ⌘↵
                    </span>
                  </>
                )}
              </button>
            </div>
          </div>
        </form>

        <div className="mt-5 border-t border-slate-100 pt-4">
          <ExamplePrompts onSelect={handleSelectExample} disabled={loading} />
        </div>
      </section>

      {showTimeline ? (
        <PipelineTimeline events={events} loading={loading} terminalState={terminalState} />
      ) : null}

      {error ? (
        <section className="flex items-start gap-3 rounded-2xl border border-rose-200 bg-rose-50 p-4 shadow-sm">
          <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-rose-600 text-sm font-bold text-white">
            !
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-rose-900">Request failed</p>
            <p className="mt-0.5 text-sm text-rose-800">{error.message}</p>
            {error.code ? (
              <span className="mt-1.5 inline-flex rounded-md bg-rose-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-rose-700 ring-1 ring-rose-200">
                {error.code}
              </span>
            ) : null}
          </div>
        </section>
      ) : null}

      {response && response.status === "answered" ? (
        <ResultsPanel response={response} onReloadResponse={handleReloadResponse} />
      ) : null}

      {response && response.status !== "answered" ? (
        <RejectionPanels
          response={response}
          onClarificationPick={handleClarificationPick}
          disabled={loading}
        />
      ) : null}

      {!response && !loading && !error && events.length === 0 ? (
        <section className="grid gap-3 sm:grid-cols-3">
          {[
            {
              title: "Deterministic guardrails",
              text: "Every candidate SQL query is parsed, allowlisted, LIMIT-rewritten and executed by a read-only database role.",
            },
            {
              title: "Grounded narrative",
              text: "The summary is checked against returned cells; ungrounded claims are dropped with a structured warning.",
            },
            {
              title: "Replayable provenance",
              text: "Inspect validated SQL, glossary bindings, EXPLAIN metadata and attempts, then replay without calling the LLM.",
            },
          ].map((item) => (
            <div
              key={item.title}
              className="rounded-2xl border border-slate-200 bg-white/80 p-4 shadow-sm backdrop-blur"
            >
              <h2 className="text-sm font-semibold text-slate-900">{item.title}</h2>
              <p className="mt-1.5 text-xs leading-5 text-slate-600">{item.text}</p>
            </div>
          ))}
        </section>
      ) : null}

      <footer className="pb-4 text-center text-[11px] text-slate-400">
        Local demo · read-only analytics sandbox · model output is treated as untrusted SQL
      </footer>
    </div>
  );
}
