export type LearningEventType =
  | "teaching_selected"
  | "agent_start"
  | "token"
  | "stage_changed"
  | "review_required"
  | "review_pass"
  | "review_reject"
  | "scene_ready"
  | "error"
  | "done";

export interface LearningEvent {
  type: LearningEventType;
  data: Record<string, unknown>;
}

export interface GoalCandidate { id: string; name: string; }

interface ApiErrorPayload {
  reason?: string;
  candidate_nodes?: GoalCandidate[];
  code?: string;
  message?: string;
  retryable?: boolean;
  operation_id?: string;
}

export class LearningRequestError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly operationId?: string;
  readonly reason?: string;
  readonly candidates: GoalCandidate[];

  constructor({
    message,
    code = "CONNECTION_FAILED",
    retryable = true,
    operationId, reason, candidates = [],
  }: {
    message: string;
    code?: string;
    retryable?: boolean;
    operationId?: string;
    reason?: string;
    candidates?: GoalCandidate[];
  }) {
    super(message);
    this.name = "LearningRequestError";
    this.code = code;
    this.retryable = retryable;
    this.operationId = operationId;
    this.reason = reason;
    this.candidates = candidates;
  }
}

export function errorFromPayload(payload: Record<string, unknown> | ApiErrorPayload, status?: number): LearningRequestError {
  const message = typeof payload.message === "string"
    ? payload.message
    : "学习请求暂时无法完成，请重试。";
  const code = typeof payload.code === "string" ? payload.code : "REQUEST_FAILED";
  const retryable = typeof payload.retryable === "boolean"
    ? payload.retryable
    : status === undefined || status >= 500 || status === 429;
  const operationId = typeof payload.operation_id === "string" ? payload.operation_id : undefined;
  const candidates = Array.isArray(payload.candidate_nodes) ? payload.candidate_nodes.filter(
    (node): node is GoalCandidate => typeof node === "object" && node !== null
      && typeof node.id === "string" && typeof node.name === "string",
  ) : [];
  const reason = typeof payload.reason === "string" ? payload.reason : undefined;
  return new LearningRequestError({ message, code, retryable, operationId, reason, candidates });
}

export async function* parseSseStream(stream: ReadableStream<Uint8Array>): AsyncGenerator<LearningEvent> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let eventName = "message";
  let dataLines: string[] = [];

  const dispatch = (): LearningEvent | undefined => {
    if (dataLines.length === 0) {
      eventName = "message";
      return undefined;
    }
    const data = parseEventData(dataLines.join("\n"));
    const type = eventName as LearningEventType;
    eventName = "message";
    dataLines = [];
    return { type, data };
  };

  const consumeLine = (line: string): LearningEvent | undefined => {
    if (line === "") {
      return dispatch();
    }
    if (line.startsWith(":")) {
      return undefined;
    }
    const separator = line.indexOf(":");
    const field = separator === -1 ? line : line.slice(0, separator);
    const value = separator === -1 ? "" : line.slice(separator + 1).replace(/^ /, "");
    if (field === "event") {
      eventName = value;
    } else if (field === "data") {
      dataLines.push(value);
    }
    return undefined;
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        if (buffer) {
          const event = consumeLine(stripTrailingCarriageReturn(buffer));
          if (event) {
            yield event;
          }
        }
        const event = dispatch();
        if (event) {
          yield event;
        }
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      let newlineIndex = buffer.indexOf("\n");
      while (newlineIndex !== -1) {
        const event = consumeLine(stripTrailingCarriageReturn(buffer.slice(0, newlineIndex)));
        if (event) {
          yield event;
        }
        buffer = buffer.slice(newlineIndex + 1);
        newlineIndex = buffer.indexOf("\n");
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseEventData(rawData: string): Record<string, unknown> {
  try {
    const data = JSON.parse(rawData) as unknown;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      return data as Record<string, unknown>;
    }
  } catch {
    // The API contract requires object JSON; surface malformed data as a safe client error.
  }
  throw new LearningRequestError({
    message: "学习服务返回了无法识别的数据，请重试。",
    code: "INVALID_EVENT",
    retryable: true,
  });
}

function stripTrailingCarriageReturn(line: string): string {
  return line.endsWith("\r") ? line.slice(0, -1) : line;
}
