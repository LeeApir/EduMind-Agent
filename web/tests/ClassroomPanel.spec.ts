import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ClassroomPanel from "../src/components/ClassroomPanel.vue";
import {
  ClassroomSpeechError,
  type ClassroomMessage,
  type ClassroomMode,
  type ClassroomOperation,
  type ClassroomSnapshot,
  type CompanionRole,
} from "../src/api/classroom";

const snapshot: ClassroomSnapshot = {
  learning_unit_id: "unit-1",
  revision: 1,
  message_cursor: 0,
  scene_key: "intro",
  scene_version: 1,
  scene_progress: 0,
  mode: "focus",
  enabled_roles: [],
  paused: false,
};

const committedMessages: ClassroomMessage[] = [
  { id: "m-1", cursor: 1, role: "student", scene_key: "intro", scene_version: 1, text: "为什么先保存后继？" },
  { id: "m-2", cursor: 2, role: "beginner", scene_key: "intro", scene_version: 1, text: "先保存后继再改前驱" },
];

const stubs = {
  NButton: {
    props: ["disabled", "attrType", "loading"],
    emits: ["click"],
    template: "<button :type=\"attrType || 'button'\" :disabled=\"disabled\" @click=\"$emit('click')\"><slot /></button>",
  },
  NTag: { template: "<span><slot /></span>" },
};

interface ModeOptions {
  mode: ClassroomMode;
  enabledRoles: CompanionRole[];
  revision: number;
  csrfToken: string;
  idempotencyKey: string;
}

function makeProps(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    unitId: "unit-1",
    csrfToken: "csrf",
    loadSnapshot: vi.fn().mockResolvedValue(snapshot),
    create: vi.fn().mockResolvedValue(snapshot),
    setMode: vi.fn(async (_unitId: string, options: ModeOptions) => ({
      ...snapshot,
      revision: options.revision + 1,
      mode: options.mode,
      enabled_roles: options.enabledRoles,
    })),
    loadMessages: vi.fn().mockResolvedValue({ messages: [], last_message_cursor: 0 }),
    loadOperation: vi.fn().mockResolvedValue({
      id: "op-1", status: "published", learning_unit_id: "unit-1", kind: "speech", base_revision: 1,
    } as ClassroomOperation),
    ...overrides,
  };
}

function mountPanel(props = makeProps()) {
  return mount(ClassroomPanel, { props, global: { stubs } });
}

describe("ClassroomPanel", () => {
  beforeEach(() => { sessionStorage.clear(); });

  it("creates the default focus classroom when none exists yet", async () => {
    const loadSnapshot = vi.fn().mockRejectedValue(
      new ClassroomSpeechError({ message: "not found", code: "NOT_FOUND", retryable: false, status: 404 }),
    );
    const create = vi.fn().mockResolvedValue(snapshot);
    const wrapper = mountPanel(makeProps({ loadSnapshot, create }));
    await flushPromises();

    expect(loadSnapshot).toHaveBeenCalledWith("unit-1");
    expect(create).toHaveBeenCalledWith("unit-1", "csrf", expect.any(String));
    expect(wrapper.get('[data-testid="mode-tag"]').text()).toBe("专注模式");
    expect(wrapper.find('[data-testid="role-toggles"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="send-speech"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("旧课堂提问功能已停止提供");
    expect(wrapper.text()).toContain("还没有历史对话");
  });

  it("renders committed transcript in focus mode without companion role controls", async () => {
    const focusMessages: ClassroomMessage[] = [
      { id: "m-1", cursor: 1, role: "student", scene_key: "intro", scene_version: 1, text: "为什么先保存后继？" },
      { id: "m-2", cursor: 2, role: "tutor", scene_key: "intro", scene_version: 1, text: "先保存后继再改前驱" },
    ];
    const loadMessages = vi.fn().mockResolvedValue({ messages: focusMessages, last_message_cursor: 2 });
    const wrapper = mountPanel(makeProps({ loadMessages }));
    await flushPromises();

    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("为什么先保存后继？");
    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("先保存后继再改前驱");
    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("启智导师");
    expect(wrapper.find('[data-testid="role-toggles"]').exists()).toBe(false);
  });

  it("switches interactive/focus mode and enables companion roles on demand", async () => {
    const setMode = vi.fn(async (_unitId: string, options: ModeOptions) => ({
      ...snapshot,
      revision: options.revision + 1,
      mode: options.mode,
      enabled_roles: options.enabledRoles,
    }));
    const wrapper = mountPanel(makeProps({ setMode }));
    await flushPromises();

    await wrapper.get('[data-testid="toggle-mode"]').trigger("click");
    await flushPromises();
    expect(setMode).toHaveBeenLastCalledWith("unit-1", expect.objectContaining({
      mode: "interactive",
      enabledRoles: ["beginner", "advanced"],
      revision: 1,
    }));
    expect(wrapper.get('[data-testid="mode-tag"]').text()).toBe("互动模式");
    expect(wrapper.find('[data-testid="role-toggles"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="role-beginner"]').attributes("aria-pressed")).toBe("true");
    expect(wrapper.get('[data-testid="role-advanced"]').attributes("aria-pressed")).toBe("true");

    await wrapper.get('[data-testid="toggle-mode"]').trigger("click");
    await flushPromises();
    expect(setMode).toHaveBeenLastCalledWith("unit-1", expect.objectContaining({
      mode: "focus",
      enabledRoles: [],
    }));
    expect(wrapper.find('[data-testid="role-toggles"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="mode-tag"]').text()).toBe("专注模式");
  });

  it("reads committed messages after refresh and never exposes a send or retry action", async () => {
    const loadMessages = vi.fn()
      .mockResolvedValueOnce({ messages: [], last_message_cursor: 0 })
      .mockResolvedValue({ messages: committedMessages, last_message_cursor: 2 });
    const wrapper = mountPanel(makeProps({ loadMessages }));
    await flushPromises();

    expect(wrapper.find("textarea").exists()).toBe(false);
    expect(wrapper.find('[data-testid="send-speech"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="retry-speech"]').exists()).toBe(false);
    await wrapper.get('[data-testid="refresh-messages"]').trigger("click");
    await flushPromises();
    expect(loadMessages).toHaveBeenCalledTimes(2);
    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("先保存后继再改前驱");
    await wrapper.setProps({ refreshToken: 1 });
    await flushPromises();
    expect(loadMessages).toHaveBeenCalledTimes(3);
    wrapper.unmount();
  });

  it.each(["accepted", "running", "failed", "cancelled", "superseded"])(
    "reads a stored %s speech status without retrying generation on reconnect",
    async (status) => {
      sessionStorage.setItem(
        "edumind:classroom:unit-1:pending",
        JSON.stringify({ key: "old-key", text: "继续讲解", operationId: "op-1" }),
      );
      const loadOperation = vi.fn().mockResolvedValue({
        id: "op-1", status, learning_unit_id: "unit-1", kind: "speech", base_revision: 1,
      });
      const fetchImpl = vi.fn();
      vi.stubGlobal("fetch", fetchImpl);
      const wrapper = mountPanel(makeProps({ loadOperation }));
      try {
        await flushPromises();
        expect(loadOperation).toHaveBeenCalledWith("op-1");
        expect(wrapper.find('[data-testid="retry-speech"]').exists()).toBe(false);
        expect(wrapper.find('[data-testid="speech-input"]').exists()).toBe(false);
        const stillPending = status === "accepted" || status === "running";
        expect(wrapper.get('[data-testid="history-notice"]').text())
          .toContain(stillPending ? "尚未确认" : "未完成");
        window.dispatchEvent(new Event("online"));
        await flushPromises();
        expect(loadOperation).toHaveBeenCalledTimes(stillPending ? 2 : 1);
        expect(fetchImpl).not.toHaveBeenCalled();
      } finally {
        wrapper.unmount();
        vi.unstubAllGlobals();
      }
    },
  );

  it("keeps an unreadable historical operation available for GET recovery", async () => {
    sessionStorage.setItem(
      "edumind:classroom:unit-1:pending",
      JSON.stringify({ key: "old-key", text: "继续讲解", operationId: "op-1" }),
    );
    const loadOperation = vi.fn().mockRejectedValue(new Error("offline"));
    const wrapper = mountPanel(makeProps({ loadOperation }));
    await flushPromises();
    expect(wrapper.get('[data-testid="history-notice"]').text()).toContain("状态未能读取");
    expect(wrapper.find('[data-testid="retry-speech"]').exists()).toBe(false);
    await wrapper.get('[data-testid="refresh-messages"]').trigger("click");
    await flushPromises();
    expect(loadOperation).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("escapes hostile content in committed historical messages", async () => {
    const hostileMessage: ClassroomMessage = {
      id: "m-x", cursor: 1, role: "tutor", scene_key: "intro", scene_version: 1,
      text: "<img src=x onerror=alert(1)><script>window.pwned=1</script>",
    };
    const wrapper = mountPanel(makeProps({
      loadMessages: vi.fn().mockResolvedValue({ messages: [hostileMessage], last_message_cursor: 1 }),
    }));
    await flushPromises();

    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.find("script").exists()).toBe(false);
    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("<img src=x onerror=alert(1)>");
    wrapper.unmount();
  });

  it("recovers a pending speech to published on remount and clears the stored key", async () => {
    sessionStorage.setItem(
      "edumind:classroom:unit-1:pending",
      JSON.stringify({ key: "old-key", text: "继续讲解", operationId: "op-1" }),
    );
    const loadOperation = vi.fn().mockResolvedValue({
      id: "op-1", status: "published", learning_unit_id: "unit-1", kind: "speech", base_revision: 1,
    } as ClassroomOperation);
    const loadMessages = vi.fn()
      .mockResolvedValueOnce({ messages: [], last_message_cursor: 0 })
      .mockResolvedValue({ messages: committedMessages, last_message_cursor: 2 });
    const wrapper = mountPanel(makeProps({ loadOperation, loadMessages }));
    await flushPromises();

    expect(loadOperation).toHaveBeenCalledWith("op-1");
    expect(wrapper.get('[data-testid="transcript"]').text()).toContain("先保存后继再改前驱");
    expect(wrapper.find('[data-testid="history-notice"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="retry-speech"]').exists()).toBe(false);
    expect(sessionStorage.getItem("edumind:classroom:unit-1:pending")).toBeNull();
  });

  it("disables a single companion role while staying interactive", async () => {
    const setMode = vi.fn(async (_unitId: string, options: ModeOptions) => ({
      ...snapshot,
      revision: options.revision + 1,
      mode: options.mode,
      enabled_roles: options.enabledRoles,
    }));
    const interactive = { ...snapshot, mode: "interactive" as const, enabled_roles: ["beginner", "advanced"] as CompanionRole[] };
    const wrapper = mountPanel(makeProps({ loadSnapshot: vi.fn().mockResolvedValue(interactive), setMode }));
    await flushPromises();

    await wrapper.get('[data-testid="role-beginner"]').trigger("click");
    await flushPromises();

    expect(setMode).toHaveBeenLastCalledWith("unit-1", expect.objectContaining({
      mode: "interactive",
      enabledRoles: ["advanced"],
    }));
    expect(wrapper.get('[data-testid="role-beginner"]').attributes("aria-pressed")).toBe("false");
    expect(wrapper.get('[data-testid="role-advanced"]').attributes("aria-pressed")).toBe("true");
  });
});
