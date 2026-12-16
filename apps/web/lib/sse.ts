import { API_BASE_URL, errorFromResponse, readJsonPayload } from "./api";
import type {
  AskRequest,
  AskResponse,
  ConfigMode,
  StreamError,
  StreamTransitionEvent,
} from "./types";

export interface StreamAskOptions {
  question: string;
  config: ConfigMode;
  signal?: AbortSignal;
  onTransition?: (event: StreamTransitionEvent) => void;
  onResult?: (result: AskResponse) => void;
  onError?: (error: StreamError) => void;
}

export interface StreamAskResult {
  receivedResult: boolean;
  receivedError: boolean;
}

interface ParsedFrame {
  event: string;
  data: string;
}

function parseFrame(frame: string): ParsedFrame | null {
  let event = "message";
  const dataLines: string[] = [];

  for (const rawLine of frame.split("\n")) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (!line || line.startsWith(":")) {
      continue;
    }
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      const value = line.slice("data:".length);
      dataLines.push(value.startsWith(" ") ? value.slice(1) : value);
    }
  }

  if (dataLines.length === 0) {
    return null;
  }
  return { event, data: dataLines.join("\n") };
}

export async function streamAsk({
  question,
  config,
  signal,
  onTransition,
  onResult,
  onError,
}: StreamAskOptions): Promise<StreamAskResult> {
  const requestBody: AskRequest = { question, config };
  const response = await fetch(`${API_BASE_URL}/ask/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(requestBody),
    signal,
    cache: "no-store",
  });

  if (!response.ok) {
    const payload = await readJsonPayload(response);
    throw errorFromResponse(response, payload);
  }
  if (!response.body) {
    throw new Error("The browser did not expose a readable SSE response body.");
  }

  let receivedResult = false;
  let receivedError = false;

  const dispatch = (frame: string) => {
    const parsed = parseFrame(frame);
    if (!parsed) {
      return;
    }
    let payload: unknown;
    try {
      payload = JSON.parse(parsed.data) as unknown;
    } catch {
      return;
    }

    if (parsed.event === "transition") {
      onTransition?.(payload as StreamTransitionEvent);
      return;
    }
    if (parsed.event === "result") {
      receivedResult = true;
      onResult?.(payload as AskResponse);
      return;
    }
    if (parsed.event === "error") {
      receivedError = true;
      const errorPayload =
        payload && typeof payload === "object"
          ? (payload as { code?: unknown; message?: unknown })
          : {};
      onError?.({
        code: typeof errorPayload.code === "string" ? errorPayload.code : "stream_error",
        message:
          typeof errorPayload.message === "string"
            ? errorPayload.message
            : "The server reported a streaming error.",
      });
    }
  };

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, "\n");

      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        dispatch(frame);
        boundary = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatch(buffer);
    }
  } finally {
    reader.releaseLock();
  }

  return { receivedResult, receivedError };
}
