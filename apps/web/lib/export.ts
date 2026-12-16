function csvCell(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  let text: string;
  if (typeof value === "boolean") {
    text = value ? "true" : "false";
  } else if (typeof value === "string") {
    text = value;
  } else if (typeof value === "number" || typeof value === "bigint") {
    text = String(value);
  } else {
    try {
      text = JSON.stringify(value);
    } catch {
      text = String(value);
    }
  }
  if (/[",\r\n]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

export function rowsToCsv(columns: string[], rows: unknown[][]): string {
  const lines = [columns.map((column) => csvCell(column)).join(",")];
  for (const row of rows) {
    lines.push(row.map((cell) => csvCell(cell)).join(","));
  }
  return `${lines.join("\r\n")}\r\n`;
}

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function safeFilename(name: string): string {
  return name.replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "themisql-results";
}

export function downloadRowsCsv(
  columns: string[],
  rows: unknown[][],
  filename = "themisql-results",
): void {
  const blob = new Blob(["\uFEFF", rowsToCsv(columns, rows)], {
    type: "text/csv;charset=utf-8",
  });
  triggerDownload(blob, `${safeFilename(filename)}.csv`);
}

export function downloadRowsJson(
  columns: string[],
  rows: unknown[][],
  filename = "themisql-results",
): void {
  const objects = rows.map((row) => {
    const record: Record<string, unknown> = {};
    columns.forEach((column, index) => {
      record[column] = row[index] ?? null;
    });
    return record;
  });
  const payload = {
    columns,
    rows: objects,
    row_count: objects.length,
    exported_at: new Date().toISOString(),
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], {
    type: "application/json;charset=utf-8",
  });
  triggerDownload(blob, `${safeFilename(filename)}.json`);
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
