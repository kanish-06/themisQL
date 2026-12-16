export function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) {
    return "—";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? String(value) : String(value);
  }
  if (typeof value === "string") {
    return value;
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) {
    return "—";
  }
  if (ms < 1) {
    return "<1 ms";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  return `${(ms / 1000).toFixed(2)} s`;
}

export function humanizeToken(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  return value
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

export function shortHash(value: string | null | undefined, length = 10): string {
  if (!value) {
    return "—";
  }
  if (value.length <= length * 2 + 1) {
    return value;
  }
  return `${value.slice(0, length)}…${value.slice(-length)}`;
}

export function splitCostDiagnostic(error: string | null | undefined): {
  main: string;
  hints: string[];
} {
  if (!error) {
    return { main: "", hints: [] };
  }
  const marker = /(?:\s*\|\s*)?Hints:\s*/i;
  const match = marker.exec(error);
  if (!match) {
    return { main: error, hints: [] };
  }
  const main = error.slice(0, match.index).trim();
  const hintsText = error.slice(match.index + match[0].length).trim();
  const hints = hintsText
    .split(/(?<=[.!?;])\s+/)
    .map((hint) => hint.trim())
    .filter(Boolean);
  return { main, hints };
}

export function warningLabel(code: string): string {
  if (code === "summary_grounding_failed") {
    return "Summary withheld: grounding check failed";
  }
  if (code.startsWith("cost_yellow")) {
    return "Cost gate: yellow plan";
  }
  if (code.startsWith("cost_warning")) {
    return "Cost gate advisory";
  }
  if (code === "empty_result") {
    return "Query returned no rows";
  }
  return humanizeToken(code);
}

export function isAnswered(response: { status: string }): boolean {
  return response.status === "answered";
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function extractGuardrailChecks(
  report: Record<string, unknown> | null,
): Array<{ name: string; status: string; detail: string }> {
  if (!report || !Array.isArray(report.checks)) {
    return [];
  }
  return report.checks
    .map((item) => {
      const record = asRecord(item);
      if (!record) {
        return null;
      }
      const name = typeof record.name === "string" ? record.name : "check";
      const status = typeof record.status === "string" ? record.status : "unknown";
      const detail = typeof record.detail === "string" ? record.detail : "";
      return { name, status, detail };
    })
    .filter((item): item is { name: string; status: string; detail: string } => item !== null);
}
