"use client";

import { useMemo, useState } from "react";

import { downloadRowsCsv, downloadRowsJson } from "@/lib/export";
import { formatCellValue } from "@/lib/format";

interface DataTableProps {
  columns: string[];
  rows: unknown[][];
  truncated?: boolean;
  rowCount?: number;
  exportName?: string;
  compact?: boolean;
}

type SortDirection = "asc" | "desc";

interface SortState {
  columnIndex: number;
  direction: SortDirection;
}

function compareCells(left: unknown, right: unknown): number {
  const leftEmpty = left === null || left === undefined || left === "";
  const rightEmpty = right === null || right === undefined || right === "";
  if (leftEmpty || rightEmpty) {
    if (leftEmpty && rightEmpty) {
      return 0;
    }
    return leftEmpty ? 1 : -1;
  }

  const leftNumber =
    typeof left === "number"
      ? left
      : typeof left === "string" && left.trim() !== "" && !Number.isNaN(Number(left))
        ? Number(left)
        : null;
  const rightNumber =
    typeof right === "number"
      ? right
      : typeof right === "string" && right.trim() !== "" && !Number.isNaN(Number(right))
        ? Number(right)
        : null;

  if (leftNumber !== null && rightNumber !== null) {
    return leftNumber - rightNumber;
  }
  if (typeof left === "boolean" && typeof right === "boolean") {
    return Number(left) - Number(right);
  }
  return formatCellValue(left).localeCompare(formatCellValue(right), undefined, {
    numeric: true,
    sensitivity: "base",
  });
}

export default function DataTable({
  columns,
  rows,
  truncated = false,
  rowCount,
  exportName = "themisql-results",
  compact = false,
}: DataTableProps) {
  const [sort, setSort] = useState<SortState | null>(null);

  const sortedRows = useMemo(() => {
    if (!sort) {
      return rows;
    }
    const direction = sort.direction === "asc" ? 1 : -1;
    return [...rows].sort(
      (left, right) =>
        compareCells(left[sort.columnIndex], right[sort.columnIndex]) * direction,
    );
  }, [rows, sort]);

  const toggleSort = (columnIndex: number) => {
    setSort((current) => {
      if (!current || current.columnIndex !== columnIndex) {
        return { columnIndex, direction: "asc" };
      }
      if (current.direction === "asc") {
        return { columnIndex, direction: "desc" };
      }
      return null;
    });
  };

  const exportDisabled = columns.length === 0 || rows.length === 0;

  return (
    <section className="overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--bg-elevated)] shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border)] px-4 py-3 sm:px-5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-[var(--text)]">Result rows</h2>
          <span className="rounded-full bg-[var(--bg-muted)] px-2 py-0.5 text-[11px] font-semibold text-[var(--text-muted)]">
            {rowCount ?? rows.length} {rowCount === 1 ? "row" : "rows"}
          </span>
          {truncated ? (
            <span className="rounded-full bg-[var(--warning-light)] px-2 py-0.5 text-[11px] font-semibold text-[var(--warning-text)] ring-1 ring-[var(--warning)]/30">
              Truncated at row cap
            </span>
          ) : null}
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={exportDisabled}
            onClick={() => downloadRowsCsv(columns, sortedRows, exportName)}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-muted)] transition hover:border-[var(--primary)] hover:text-[var(--primary)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:opacity-50"
          >
            Export CSV
          </button>
          <button
            type="button"
            disabled={exportDisabled}
            onClick={() => downloadRowsJson(columns, sortedRows, exportName)}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg-elevated)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-muted)] transition hover:border-[var(--primary)] hover:text-[var(--primary)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:opacity-50"
          >
            Export JSON
          </button>
        </div>
      </div>

      {columns.length === 0 ? (
        <div className="px-4 py-8 text-center text-sm text-[var(--text-muted)]">
          No columns were returned for this query.
        </div>
      ) : (
        <div
          className={`scrollbar-thin overflow-auto ${
            compact ? "max-h-64" : "max-h-[480px]"
          }`}
        >
          <table className="min-w-full border-collapse text-left text-sm">
            <thead className="sticky top-0 z-10 bg-[var(--bg-muted)]/95 backdrop-blur">
              <tr>
                {columns.map((column, columnIndex) => {
                  const active = sort?.columnIndex === columnIndex;
                  return (
                    <th
                      key={`${column}-${columnIndex}`}
                      scope="col"
                      className="whitespace-nowrap border-b border-[var(--border)] px-3 py-2.5 text-xs font-semibold text-[var(--text-muted)] first:pl-4 last:pr-4"
                    >
                      <button
                        type="button"
                        onClick={() => toggleSort(columnIndex)}
                        className="inline-flex items-center gap-1.5 rounded text-left uppercase tracking-wide hover:text-[var(--primary)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
                        title={`Sort by ${column}`}
                      >
                        <span>{column}</span>
                        <span
                          className={`text-[10px] ${
                            active ? "text-[var(--primary)]" : "text-[var(--text-muted)]"
                          }`}
                          aria-hidden="true"
                        >
                          {active ? (sort?.direction === "asc" ? "▲" : "▼") : "↕"}
                        </span>
                      </button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {sortedRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={columns.length}
                    className="px-4 py-8 text-center text-sm text-[var(--text-muted)]"
                  >
                    Query succeeded but returned zero rows.
                  </td>
                </tr>
              ) : (
                sortedRows.map((row, rowIndex) => (
                  <tr
                    key={rowIndex}
                    className="border-b border-[var(--border-muted)] last:border-b-0 hover:bg-[var(--primary-light)]/40"
                  >
                    {columns.map((column, columnIndex) => (
                      <td
                        key={`${rowIndex}-${column}-${columnIndex}`}
                        className={`max-w-[360px] truncate whitespace-nowrap px-3 py-2.5 text-[var(--text)] first:pl-4 last:pr-4 ${
                          typeof row[columnIndex] === "number" ||
                          (typeof row[columnIndex] === "string" &&
                            row[columnIndex] !== "" &&
                            !Number.isNaN(Number(row[columnIndex])))
                            ? "font-mono text-[13px] tabular-nums"
                            : ""
                        }`}
                        title={formatCellValue(row[columnIndex])}
                      >
                        {formatCellValue(row[columnIndex])}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}