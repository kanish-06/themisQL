import type {
  AskRequest,
  AskResponse,
  ConfigMode,
  ReplayRequest,
  ReplayResponse,
} from "./types";

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly payload?: unknown;

  constructor(message: string, status: number, code?: string, payload?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

function detailMessage(detail: unknown): string | undefined {
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === "string") {
          return item;
        }
        if (item && typeof item === "object" && "msg" in item) {
          const msg = (item as { msg?: unknown }).msg;
          return typeof msg === "string" ? msg : undefined;
        }
        return undefined;
      })
      .filter((item): item is string => Boolean(item));
    if (messages.length > 0) {
      return messages.join("; ");
    }
  }
  if (detail && typeof detail === "object") {
    try {
      return JSON.stringify(detail);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

export async function readJsonPayload(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

export function errorFromResponse(response: Response, payload: unknown): ApiError {
  const body =
    payload && typeof payload === "object"
      ? (payload as { error?: unknown; error_code?: unknown; detail?: unknown })
      : {};
  const message =
    (typeof body.error === "string" && body.error) ||
    detailMessage(body.detail) ||
    `Request failed with HTTP ${response.status}`;
  const code = typeof body.error_code === "string" ? body.error_code : undefined;
  return new ApiError(message, response.status, code, payload);
}

export async function askQuestion(
  question: string,
  config: ConfigMode,
  signal?: AbortSignal,
): Promise<AskResponse> {
  const requestBody: AskRequest = { question, config };
  const response = await fetch(`${API_BASE_URL}/ask`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(requestBody),
    signal,
    cache: "no-store",
  });
  const payload = await readJsonPayload(response);
  if (!response.ok) {
    throw errorFromResponse(response, payload);
  }
  return payload as AskResponse;
}

export async function getAsk(requestId: string, signal?: AbortSignal): Promise<AskResponse> {
  const response = await fetch(`${API_BASE_URL}/ask/${encodeURIComponent(requestId)}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
    cache: "no-store",
  });
  const payload = await readJsonPayload(response);
  if (!response.ok) {
    throw errorFromResponse(response, payload);
  }
  return payload as AskResponse;
}

export async function replayAsk(
  requestId: string,
  body?: ReplayRequest,
  signal?: AbortSignal,
): Promise<ReplayResponse> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body) {
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(
    `${API_BASE_URL}/ask/${encodeURIComponent(requestId)}/replay`,
    {
      method: "POST",
      headers,
      body: body ? JSON.stringify(body) : undefined,
      signal,
      cache: "no-store",
    },
  );
  const payload = await readJsonPayload(response);
  if (!response.ok) {
    throw errorFromResponse(response, payload);
  }
  return payload as ReplayResponse;
}

export function requestPermalink(requestId: string): string {
  if (typeof window === "undefined") {
    return `/?request_id=${encodeURIComponent(requestId)}`;
  }
  return `${window.location.origin}${window.location.pathname}?request_id=${encodeURIComponent(
    requestId,
  )}`;
}
