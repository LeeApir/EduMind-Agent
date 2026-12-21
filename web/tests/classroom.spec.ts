import { describe, expect, it, vi } from "vitest";

import {
  controlClassroom,
  createClassroom,
  exitDebate,
  loadClassroom,
  loadClassroomMessages,
  loadClassroomOperation,
  loadDebateResult,
  setClassroomMode,
  streamDebate,
  submitPerspectiveFeedback,
  type ClassroomSpeechEvent,
} from "../src/api/classroom";

const encoder = new TextEncoder();

function streamResponse(chunks: Array<string | Uint8Array>): Response {
  return new Response(new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
      }
      controller.close();
    },
  }), { headers: { "Content-Type": "text/event-stream" } });
}

const snapshot = {
  learning_unit_id: "unit-1", revision: 1, message_cursor: 0,
  scene_key: "intro", scene_version: 1, scene_progress: 0,
  mode: "focus", enabled_roles: [], paused: false,
};

describe("classroom API client", () => {
  it("starts the fixed debate with CAS and only emits durable ready after review", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(streamResponse([
      'event: agent_start\ndata: {"operation_id":"op-debate"}\n\n',
      'event: stage_changed\ndata: {"stage":"reviewing"}\n\n',
      'event: review_pass\ndata: {"operation_id":"op-debate","kind":"debate"}\n\n',
      'event: debate_ready\ndata: {"result_id":"result-1"}\n\n',
      'event: done\ndata: {"status":"published"}\n\n',
    ]));
    const received: ClassroomSpeechEvent[] = [];
    await streamDebate({ unitId: "unit-1", question: "怎么选？", revision: 3,
      csrfToken: "csrf", idempotencyKey: "debate-request-key-1", fetchImpl,
      onEvent: (event) => received.push(event) });
    expect(received.map((event) => event.type)).toEqual([
      "agent_start", "stage_changed", "review_pass", "debate_ready", "done",
    ]);
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom/debate",
      expect.objectContaining({ method: "POST", body: JSON.stringify({
        preset: "array-vs-linked-list", question: "怎么选？",
      }), headers: expect.objectContaining({
        "If-Match-Classroom-Revision": "3", "Idempotency-Key": "debate-request-key-1",
        "X-CSRF-Token": "csrf",
      }) }),
    );
  });

  it("does not turn a rejected review into a published debate", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(streamResponse([
      'event: agent_start\ndata: {"operation_id":"op-debate"}\n\n',
      'event: error\ndata: {"code":"REVIEW_REJECTED","retryable":false}\n\n',
    ]));
    await expect(streamDebate({ unitId: "unit-1", question: "怎么选？", revision: 1,
      csrfToken: "csrf", idempotencyKey: "debate-request-key-2", fetchImpl,
      onEvent: vi.fn() })).rejects.toMatchObject({
      code: "REVIEW_REJECTED", retryable: false, operationId: "op-debate",
    });
  });

  it("reads the reviewed result and exits with the original CAS receipt key", async () => {
    const fetchImpl = vi.fn().mockImplementation(async () =>
      Response.json({ id: "result-1", status: "published" }));
    await expect(loadDebateResult("unit-1", "result-1", fetchImpl)).resolves.toMatchObject({
      id: "result-1", status: "published",
    });
    await exitDebate("unit-1", "result-1", 2, "csrf", "debate-exit-key-01", fetchImpl);
    expect(fetchImpl).toHaveBeenLastCalledWith(
      "/api/learning-units/unit-1/classroom/debate/result-1/exit",
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({
        "If-Match-Classroom-Revision": "2", "Idempotency-Key": "debate-exit-key-01",
      }) }),
    );
  });

  it("submits only an explicit helpful perspective with CSRF and idempotency", async () => {
    const fetchImpl = vi.fn().mockImplementation(async () => Response.json({
      evidence_id: "evidence-1", profile_version: 3, update_status: "updated",
    }, { status: 202 }));
    const receipt = await submitPerspectiveFeedback(
      "unit-1", "result-1", "academic", "csrf", "feedback-key-0001", fetchImpl,
    );
    expect(receipt).toMatchObject({ evidence_id: "evidence-1", profile_version: 3 });
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom/debate/result-1/feedback",
      expect.objectContaining({ method: "POST", body: JSON.stringify({
        perspective: "academic", feedback: "helpful",
      }), headers: expect.objectContaining({
        "X-CSRF-Token": "csrf", "Idempotency-Key": "feedback-key-0001",
      }) }),
    );
  });
  it("reads a snapshot and creates a classroom with CSRF and idempotency headers", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot)));
    await expect(loadClassroom("unit-1", fetchImpl)).resolves.toMatchObject({ mode: "focus" });
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom",
      expect.objectContaining({ credentials: "same-origin" }),
    );

    const createFetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot), { status: 201 }));
    await expect(createClassroom("unit-1", "c".repeat(64), "k".repeat(16), createFetch))
      .resolves.toMatchObject({ revision: 1 });
    expect(createFetch).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "X-CSRF-Token": "c".repeat(64),
          "Idempotency-Key": "k".repeat(16),
        }),
      }),
    );
  });

  it("switches mode with a CAS revision header and role body", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ...snapshot, revision: 2, mode: "interactive", enabled_roles: ["beginner", "advanced"],
    })));
    await expect(setClassroomMode("unit-1", {
      mode: "interactive",
      enabledRoles: ["beginner", "advanced"],
      revision: 1,
      csrfToken: "c".repeat(64),
      idempotencyKey: "k".repeat(16),
    }, fetchImpl)).resolves.toMatchObject({ revision: 2, mode: "interactive" });
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom/mode",
      expect.objectContaining({
        method: "PATCH",
        headers: expect.objectContaining({ "If-Match-Classroom-Revision": "1" }),
        body: JSON.stringify({ mode: "interactive", enabled_roles: ["beginner", "advanced"] }),
      }),
    );
  });

  it("sends learning controls with revision, idempotency, and selected resource", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(Response.json({ ...snapshot, revision: 2 }));
    await controlClassroom({
      unitId: "unit-1", action: "select_resource", resourceType: "code",
      revision: 1, csrfToken: "csrf", idempotencyKey: "request-1", fetchImpl,
    });
    expect(fetchImpl).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom/controls",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "If-Match-Classroom-Revision": "1", "Idempotency-Key": "request-1",
          "X-CSRF-Token": "csrf",
        }),
        body: JSON.stringify({ action: "select_resource", resource_type: "code" }),
      }),
    );
  });

  it("pages messages with an after cursor and reads operation status", async () => {
    const messagesFetch = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({
      messages: [], last_message_cursor: 3,
    }))));
    await expect(loadClassroomMessages("unit-1", 0, messagesFetch)).resolves.toMatchObject({ last_message_cursor: 3 });
    expect(messagesFetch).toHaveBeenCalledWith(
      "/api/learning-units/unit-1/classroom/messages",
      expect.objectContaining({ credentials: "same-origin" }),
    );
    await loadClassroomMessages("unit-1", 3, messagesFetch);
    expect(messagesFetch).toHaveBeenLastCalledWith(
      "/api/learning-units/unit-1/classroom/messages?after=3",
      expect.anything(),
    );

    const operationFetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      id: "op-1", status: "published", learning_unit_id: "unit-1", kind: "speech", base_revision: 1,
    })));
    await expect(loadClassroomOperation("op-1", operationFetch)).resolves.toMatchObject({ status: "published" });
    expect(operationFetch).toHaveBeenCalledWith(
      "/api/classroom-operations/op-1",
      expect.objectContaining({ credentials: "same-origin" }),
    );
  });

  it("maps a failed historical message read to the original error", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(Response.json({
      code: "MESSAGE_CURSOR_INVALID",
      message: "Message cursor exceeds the current classroom.",
      retryable: false,
    }, { status: 409 }));
    await expect(loadClassroomMessages("unit-1", 99, fetchImpl)).rejects.toMatchObject({
      code: "MESSAGE_CURSOR_INVALID", status: 409, retryable: false,
    });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
});
