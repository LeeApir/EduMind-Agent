import { describe, expect, it } from "vitest";

import {
  LearningRequestError,
  parseSseStream,
  errorFromPayload,
} from "../src/api/learningSessions";

const encoder = new TextEncoder();

function streamFromChunks(chunks: Array<string | Uint8Array>): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
      }
      controller.close();
    },
  });
}

describe("shared SSE decoder", () => {
  it("parses split Unicode chunks, multiple events, and stream completion", async () => {
    const events = [] as Array<{ type: string; data: Record<string, unknown> }>;
    const unicode = encoder.encode("链表");
    const chunks = [
      "event: agent_start\r\ndata: {\"operation_id\":\"op-1\",\"stage\":\"preparing\"}\r\n\r\n",
      "event: token\ndata: {\"operation_id\":\"op-1\",\"temporary\":true,\"delta\":\"",
      unicode.slice(0, 2),
      unicode.slice(2),
      "\"}\n\nevent: done\ndata: {\"operation_id\":\"op-1\",\"status\":\"published\"}\n\n",
    ];
    for await (const event of parseSseStream(streamFromChunks(chunks))) events.push(event);

    expect(events).toEqual([
      { type: "agent_start", data: { operation_id: "op-1", stage: "preparing" } },
      { type: "token", data: { operation_id: "op-1", temporary: true, delta: "链表" } },
      { type: "done", data: { operation_id: "op-1", status: "published" } },
    ]);
  });

  it("retains repeated tokens and reports an authoritative error payload", async () => {
    const chunks = [
      'event: token\ndata: {"delta":"。"}\n\n',
      'event: token\ndata: {"delta":"。"}\n\n',
      'event: error\ndata: {"code":"PROVIDER_UNAVAILABLE","retryable":true,"operation_id":"op-1"}\n\n',
    ];
    const events = [];
    for await (const event of parseSseStream(streamFromChunks(chunks))) events.push(event);
    expect(events.map(event => event.type)).toEqual(["token","token","error"]);
    expect(errorFromPayload(events[2]!.data)).toMatchObject({code:"PROVIDER_UNAVAILABLE",retryable:true,operationId:"op-1"});
    expect(errorFromPayload({code:"RATE_LIMITED"},429)).toBeInstanceOf(LearningRequestError);
  });

  it("rejects malformed SSE data rather than displaying it", async () => {
    const events = [] as unknown[];
    const stream = streamFromChunks(["event: token\ndata: not-json\n\n"]);

    await expect(async () => {
      for await (const event of parseSseStream(stream)) {
        events.push(event);
      }
    }).rejects.toMatchObject({ code: "INVALID_EVENT" });
    expect(events).toEqual([]);
  });
});
