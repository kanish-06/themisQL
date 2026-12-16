"use client";

import type { ConfigMode } from "@/lib/types";

interface ConfigSelectorProps {
  value: ConfigMode;
  onChange: (value: ConfigMode) => void;
  disabled?: boolean;
}

const CONFIGS: Array<{
  value: ConfigMode;
  label: string;
  name: string;
  description: string;
}> = [
  {
    value: "c0",
    label: "C0",
    name: "Baseline",
    description: "Full schema · single shot",
  },
  {
    value: "c1",
    label: "C1",
    name: "Pruned",
    description: "Pruned schema · single shot",
  },
  {
    value: "c2",
    label: "C2",
    name: "Glossary",
    description: "Pruned + glossary · single shot",
  },
  {
    value: "c3",
    label: "C3",
    name: "Full gate",
    description: "Pruned + glossary + repair + cost gate",
  },
];

export default function ConfigSelector({ value, onChange, disabled = false }: ConfigSelectorProps) {
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="text-xs font-semibold uppercase tracking-[0.14em] text-[var(--text-muted)]">
          Pipeline preset
        </span>
        <span className="text-xs text-[var(--text-muted)]">Higher presets add deterministic guardrails</span>
      </div>
      <div
        role="radiogroup"
        aria-label="Pipeline preset"
        className="grid grid-cols-2 gap-2 lg:grid-cols-4"
      >
        {CONFIGS.map((option) => {
          const selected = option.value === value;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={disabled}
              onClick={() => onChange(option.value)}
              className={`rounded-xl border p-3 text-left transition focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] focus-visible:ring-offset-2 disabled:opacity-60 ${
                selected
                  ? "border-[var(--primary)] bg-[var(--primary-light)] shadow-sm ring-1 ring-[var(--primary)]"
                  : "border-[var(--border)] bg-[var(--bg-elevated)] hover:border-[var(--primary)] hover:bg-[var(--primary-light)]/40"
              }`}
            >
              <span className="flex items-center justify-between gap-2">
                <span
                  className={`inline-flex rounded-md px-1.5 py-0.5 text-xs font-bold ${
                    selected ? "bg-[var(--primary)] text-[var(--text-inverse)]" : "bg-[var(--bg-muted)] text-[var(--text)]"
                  }`}
                >
                  {option.label}
                </span>
                <span
                  className={`text-[10px] font-semibold uppercase tracking-wide ${
                    selected ? "text-[var(--primary)]" : "text-[var(--text-muted)]"
                  }`}
                >
                  {option.name}
                </span>
              </span>
              <span className="mt-2 block text-xs leading-5 text-[var(--text-muted)]">
                {option.description}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}