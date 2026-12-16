"use client";

interface ExamplePromptsProps {
  onSelect: (prompt: string) => void;
  disabled?: boolean;
}

const EXAMPLES: Array<{ label: string; prompt: string }> = [
  {
    label: "Net revenue by month",
    prompt: "What was total net revenue by month in 2024?",
  },
  {
    label: "Active customers by channel",
    prompt: "How many active customers are there by acquisition channel?",
  },
  {
    label: "Average order value",
    prompt: "What is average order value by month in 2024?",
  },
  {
    label: "Delivered orders",
    prompt: "How many delivered orders were there by month in 2024?",
  },
  {
    label: "Refund rate by category",
    prompt: "What is the refund rate by product category?",
  },
];

export default function ExamplePrompts({ onSelect, disabled = false }: ExamplePromptsProps) {
  return (
    <div>
      <p className="mb-2 text-xs font-semibold uppercase tracking-[0.14em] text-[var(--text-muted)]">
        Try an example
      </p>
      <div className="flex flex-wrap gap-2">
        {EXAMPLES.map((example) => (
          <button
            key={example.label}
            type="button"
            disabled={disabled}
            onClick={() => onSelect(example.prompt)}
            title={example.prompt}
            className="rounded-full border border-[var(--border)] bg-[var(--bg-elevated)] px-3 py-1.5 text-xs font-medium text-[var(--text-muted)] transition hover:border-[var(--primary)] hover:bg-[var(--primary-light)] hover:text-[var(--primary)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:opacity-60"
          >
            {example.label}
          </button>
        ))}
      </div>
    </div>
  );
}