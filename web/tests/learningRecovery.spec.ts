import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App.vue";
import { startLearningSession } from "../src/api/learningSessions";

vi.mock("../src/api/learningSessions", async (importOriginal) => ({
  ...await importOriginal<typeof import("../src/api/learningSessions")>(),
  startLearningSession: vi.fn(),
}));
const start = vi.mocked(startLearningSession);
const stubs = {
  NButton: { props: ["disabled"], emits: ["click"], template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>' },
  NInput: { props: ["value"], emits: ["update:value"], template: '<textarea @input="$emit(\'update:value\', $event.target.value)" />' },
  NTag: { template: "<span><slot /></span>" },
  ProfileCard: true, LearningPathPanel: true, PublishedLearningWorkspace: true,
};
const unit = (text = "原资源") => Response.json({ scenes: [{ resources: [
  { id: "resource-original", type: "explanation", version: 1, review_status: "passed", content: { markdown: text } },
] }] });

describe("learning request identity recovery", () => {
  let state: string;
  let reads: number;
  let unavailable: number;
  let fetchMock: ReturnType<typeof vi.fn>;
  beforeEach(() => {
    sessionStorage.clear(); start.mockReset(); state = "published"; reads = 0; unavailable = 0;
    fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/session") return Response.json({ csrf_token: "csrf" });
      if (url === "/api/learning-operations/op-original") {
        reads++;
        if (reads <= unavailable) throw new Error("lookup unavailable");
        return Response.json({ id: "op-original", status: state, learning_unit_id: state === "published" ? "unit-original" : null });
      }
      if (url === "/api/learning-units/unit-original") return unit();
      throw new Error("unexpected fetch");
    });
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => { vi.unstubAllGlobals(); sessionStorage.clear(); });
  async function begin() {
    sessionStorage.setItem("edumind:last-learning-operation", "op-original");
    const wrapper = mount(App, { global:{stubs} }); await flushPromises(); return wrapper;
  }
  it("recovers the same published resource after repeated lookup failures",async()=>{
    unavailable=2;const wrapper=await begin();
    await wrapper.get(".error-state button").trigger("click");await flushPromises();
    await wrapper.get(".error-state button").trigger("click");await flushPromises();
    expect(reads).toBe(3);expect(start).not.toHaveBeenCalled();expect(wrapper.text()).toContain("已审核正式资源");
    expect(sessionStorage.getItem("edumind:last-learning-unit")).toBe("unit-original");wrapper.unmount();
  });
  it("reads a running operation again without generating",async()=>{
    state="reviewing";const wrapper=await begin();await wrapper.get(".error-state button").trigger("click");await flushPromises();
    expect(reads).toBe(2);expect(wrapper.text()).toContain("原请求尚未发布");expect(start).not.toHaveBeenCalled();wrapper.unmount();
  });
  it("shows the original failed operation without creating a replacement",async()=>{
    state="failed";const wrapper=await begin();expect(wrapper.text()).toContain("原请求已失败或取消");
    await wrapper.get(".error-state button").trigger("click");await flushPromises();expect(reads).toBe(2);expect(start).not.toHaveBeenCalled();expect(wrapper.find('[data-testid="regenerate-learning"]').exists()).toBe(false);wrapper.unmount();
  });
});
