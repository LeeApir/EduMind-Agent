<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { NButton, NTag } from "naive-ui";

import {
  ClassroomSpeechError,
  createClassroom,
  loadClassroom,
  loadClassroomMessages,
  loadClassroomOperation,
  setClassroomMode,
  type ClassroomMessage,
  type ClassroomMessageRole,
  type ClassroomMode,
  type ClassroomOperation,
  type ClassroomSnapshot,
  type CompanionRole,
  type SetClassroomModeOptions,
} from "../api/classroom";

const props = withDefaults(defineProps<{
  unitId: string;
  csrfToken?: string;
  refreshToken?: number;
  loadSnapshot?: (unitId: string) => Promise<ClassroomSnapshot>;
  create?: (unitId: string, csrfToken: string, idempotencyKey: string) => Promise<ClassroomSnapshot>;
  setMode?: (unitId: string, options: SetClassroomModeOptions) => Promise<ClassroomSnapshot>;
  loadMessages?: (unitId: string, after: number) => Promise<{ messages: ClassroomMessage[]; last_message_cursor: number }>;
  loadOperation?: (operationId: string) => Promise<ClassroomOperation>;
}>(), {
  csrfToken: "",
  refreshToken: 0,
  loadSnapshot: (unitId: string) => loadClassroom(unitId),
  create: (unitId: string, csrfToken: string, idempotencyKey: string) => createClassroom(unitId, csrfToken, idempotencyKey),
  setMode: (unitId: string, options: SetClassroomModeOptions) => setClassroomMode(unitId, options),
  loadMessages: (unitId: string, after: number) => loadClassroomMessages(unitId, after),
  loadOperation: (operationId: string) => loadClassroomOperation(operationId),
});

const ROLE_LABELS: Record<ClassroomMessageRole, string> = {
  student: "我", tutor: "启智导师", beginner: "初学同学", advanced: "进阶同学",
  system: "系统", performance: "性能视角", engineering: "工程视角",
  academic: "学术视角", moderator: "主持人",
};
const companions: Array<{ role: CompanionRole; label: string }> = [
  { role: "beginner", label: "初学同学" },
  { role: "advanced", label: "进阶同学" },
];

const phase = ref<"loading" | "ready" | "error">("loading");
const setupError = ref("");
const snapshot = ref<ClassroomSnapshot | null>(null);
const messages = ref<ClassroomMessage[]>([]);
const modeBusy = ref(false);
const modeError = ref("");
const historyNotice = ref("");
let generation = 0;

const interactive = computed(() => snapshot.value?.mode === "interactive");

function messageOf(error: unknown): string {
  return error instanceof Error && error.message ? error.message : "课堂暂时无法使用，请重试。";
}
function isRoleEnabled(role: CompanionRole): boolean {
  return snapshot.value?.enabled_roles.includes(role) ?? false;
}

function pendingStorageKey(unitId: string): string { return `edumind:classroom:${unitId}:pending`; }
function createStorageKey(unitId: string): string { return `edumind:classroom:${unitId}:create`; }

function createIdempotencyKey(unitId: string): string {
  try {
    const existing = sessionStorage.getItem(createStorageKey(unitId));
    if (existing) return existing;
    const fresh = crypto.randomUUID();
    sessionStorage.setItem(createStorageKey(unitId), fresh);
    return fresh;
  } catch {
    return crypto.randomUUID();
  }
}

function readPendingOperation(unitId: string): string {
  try {
    const raw = sessionStorage.getItem(pendingStorageKey(unitId));
    const value = raw ? JSON.parse(raw) : null;
    return typeof value?.operationId === "string" ? value.operationId : "";
  } catch {
    return "";
  }
}

function clearPending(unitId: string): void {
  try {
    sessionStorage.removeItem(pendingStorageKey(unitId));
  } catch { /* Optional browser storage. */ }
}

async function loadTranscript(token: number): Promise<void> {
  const page = await props.loadMessages(props.unitId, 0);
  if (token !== generation) return;
  messages.value = page.messages;
}

async function ensureClassroom(token: number): Promise<void> {
  phase.value = "loading";
  setupError.value = "";
  try {
    let snap: ClassroomSnapshot;
    try {
      snap = await props.loadSnapshot(props.unitId);
    } catch (error) {
      const code = error instanceof ClassroomSpeechError ? error.code : "";
      if (code === "NOT_FOUND" && props.csrfToken) {
        snap = await props.create(props.unitId, props.csrfToken, createIdempotencyKey(props.unitId));
      } else {
        throw error;
      }
    }
    if (token !== generation) return;
    snapshot.value = snap;
    await loadTranscript(token);
    if (token !== generation) return;
    phase.value = "ready";
    void readPendingStatus(token);
  } catch (error) {
    if (token !== generation) return;
    setupError.value = messageOf(error);
    phase.value = "error";
  }
}

async function readPendingStatus(token: number): Promise<void> {
  const unitId = props.unitId;
  const operationId = readPendingOperation(unitId);
  historyNotice.value = "";
  if (!operationId) return;
  try {
    const operation = await props.loadOperation(operationId);
    if (token !== generation) return;
    if (operation.learning_unit_id !== unitId || operation.kind !== "speech") return;
    if (operation.status === "published") {
      await loadTranscript(token);
      if (token !== generation) return;
      clearPending(unitId);
    } else if (operation.status === "failed" || operation.status === "cancelled" || operation.status === "superseded") {
      clearPending(unitId);
      historyNotice.value = "上次课堂发言未完成，旧发言功能已停止提供。";
    } else {
      historyNotice.value = "上次课堂发言尚未确认，可重新读取记录。";
    }
  } catch {
    if (token === generation) historyNotice.value = "上次课堂发言状态未能读取，可重新读取记录。";
  }
}

function resetState(): void {
  phase.value = "loading";
  setupError.value = "";
  snapshot.value = null;
  messages.value = [];
  modeBusy.value = false;
  modeError.value = "";
  historyNotice.value = "";
}

watch(() => props.unitId, () => {
  const token = ++generation;
  resetState();
  if (props.unitId) void ensureClassroom(token);
}, { immediate: true });

watch(() => props.refreshToken, () => {
  if (!props.unitId || phase.value !== "ready") return;
  void refreshSnapshot();
});

async function retrySetup(): Promise<void> {
  const token = ++generation;
  await ensureClassroom(token);
}

async function refreshSnapshot(): Promise<void> {
  const token = ++generation;
  try {
    const snap = await props.loadSnapshot(props.unitId);
    if (token !== generation) return;
    snapshot.value = snap;
    await loadTranscript(token);
    if (token !== generation) return;
    phase.value = "ready";
    void readPendingStatus(token);
  } catch (error) {
    if (token !== generation) return;
    setupError.value = messageOf(error);
    phase.value = "error";
  }
}

async function applyMode(mode: ClassroomMode, roles: CompanionRole[]): Promise<void> {
  if (!snapshot.value || modeBusy.value || !props.csrfToken) return;
  const token = ++generation;
  modeBusy.value = true;
  modeError.value = "";
  try {
    const snap = await props.setMode(props.unitId, {
      mode,
      enabledRoles: roles,
      revision: snapshot.value.revision,
      csrfToken: props.csrfToken,
      idempotencyKey: crypto.randomUUID(),
    });
    if (token !== generation) return;
    snapshot.value = snap;
  } catch (error) {
    if (token !== generation) return;
    const code = error instanceof ClassroomSpeechError ? error.code : "";
    if (code === "CLASSROOM_VERSION_CONFLICT") {
      void refreshSnapshot();
    } else {
      modeError.value = messageOf(error);
    }
  } finally {
    if (token === generation) modeBusy.value = false;
  }
}

async function toggleMode(): Promise<void> {
  if (!snapshot.value) return;
  const next: ClassroomMode = snapshot.value.mode === "focus" ? "interactive" : "focus";
  const roles: CompanionRole[] = next === "interactive"
    ? (snapshot.value.enabled_roles.length ? snapshot.value.enabled_roles : ["beginner", "advanced"])
    : [];
  await applyMode(next, roles);
}

async function toggleRole(role: CompanionRole): Promise<void> {
  if (!snapshot.value) return;
  const enabled = new Set(snapshot.value.enabled_roles);
  if (enabled.has(role)) enabled.delete(role); else enabled.add(role);
  await applyMode("interactive", [...enabled].sort());
}

function handleOnline(): void {
  if (phase.value === "error") {
    void retrySetup();
  } else if (phase.value === "ready" && !modeBusy.value) {
    void refreshSnapshot();
  }
}

onMounted(() => window.addEventListener("online", handleOnline));
onBeforeUnmount(() => {
  window.removeEventListener("online", handleOnline);
  generation += 1;
});
</script>

<template>
  <section
    class="classroom-panel"
    aria-label="课堂"
    data-testid="classroom-panel"
  >
    <div class="classroom-heading">
      <div>
        <p class="eyebrow">
          课堂
        </p>
        <h2>历史课堂对话</h2>
      </div>
      <NTag
        size="small"
        :type="interactive ? 'warning' : 'info'"
        data-testid="mode-tag"
      >
        {{ interactive ? '互动模式' : '专注模式' }}
      </NTag>
    </div>

    <p
      v-if="phase === 'loading'"
      role="status"
    >
      正在进入课堂…
    </p>
    <div
      v-else-if="phase === 'error'"
      role="alert"
      data-testid="setup-error"
    >
      <p>{{ setupError }}</p>
      <NButton
        size="small"
        data-testid="retry-setup"
        @click="retrySetup"
      >
        重新进入课堂
      </NButton>
    </div>

    <template v-else>
      <div class="classroom-controls">
        <NButton
          data-testid="toggle-mode"
          :disabled="modeBusy"
          @click="toggleMode"
        >
          {{ interactive ? '关闭互动' : '开启互动' }}
        </NButton>
        <div
          v-if="interactive"
          class="role-toggles"
          data-testid="role-toggles"
        >
          <span class="role-toggle-label">参与角色</span>
          <button
            v-for="companion in companions"
            :key="companion.role"
            type="button"
            class="role-chip"
            :aria-pressed="isRoleEnabled(companion.role)"
            :data-testid="`role-${companion.role}`"
            @click="toggleRole(companion.role)"
          >
            {{ companion.label }}
          </button>
        </div>
        <p
          v-if="modeError"
          role="status"
          class="classroom-hint"
        >
          {{ modeError }}
        </p>
      </div>

      <div
        class="transcript"
        aria-label="课堂对话"
        data-testid="transcript"
      >
        <p
          v-if="!messages.length"
          class="classroom-hint"
        >
          还没有历史对话。
        </p>
        <article
          v-for="message in messages"
          :key="message.id"
          class="message"
          :class="`message-${message.role}`"
          :data-role="message.role"
        >
          <span class="message-role">{{ ROLE_LABELS[message.role] ?? message.role }}</span>
          <p class="message-text">
            {{ message.text }}
          </p>
        </article>
      </div>

      <p class="classroom-hint">
        旧课堂提问功能已停止提供，可查看已有对话。
      </p>
      <p
        v-if="historyNotice"
        role="status"
        class="classroom-notice"
        data-testid="history-notice"
      >
        {{ historyNotice }}
      </p>
      <NButton
        size="small"
        data-testid="refresh-messages"
        :disabled="modeBusy"
        @click="refreshSnapshot"
      >
        重新读取对话
      </NButton>
    </template>
  </section>
</template>

<style scoped>
.classroom-panel {
  max-width: 880px;
  margin: 28px auto;
  padding: clamp(20px, 4vw, 32px);
  background: #fbfcf9;
  border: 1px solid #cbd6d4;
  box-shadow: 6px 6px 0 #c9ddd8;
}
.classroom-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 20px;
}
.classroom-heading h2 {
  margin: 8px 0;
  font-family: Newsreader, serif;
  font-size: clamp(28px, 4vw, 42px);
  font-weight: 400;
}
.classroom-heading .eyebrow { margin: 0; color: #35656d; }
.classroom-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 14px; margin-bottom: 18px; }
.role-toggles { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.role-toggle-label { font-family: "DM Mono", monospace; font-size: 12px; letter-spacing: .08em; color: #607783; }
.role-chip {
  background: #eaf0f2;
  border: 1px solid #8aafb0;
  border-radius: 999px;
  color: #244c5a;
  cursor: pointer;
  font: inherit;
  padding: 5px 14px;
}
.role-chip[aria-pressed="true"] { background: #35656d; color: #fbfcf9; }
.role-chip:focus-visible { outline: 2px solid #f06e43; outline-offset: 2px; }
.transcript { border-top: 1px solid #cbd6d4; padding-top: 14px; }
.message { margin: 14px 0; padding: 12px 16px; background: #eaf0f2; border-left: 3px solid #8aafb0; }
.message-tutor { background: #d7e4e0; border-left-color: #35656d; }
.message-student { background: #fbfcf9; border-left-color: #f06e43; }
.message-beginner, .message-advanced { background: #eef4f2; border-left-color: #6b9a92; }
.message-role { display: block; font-family: "DM Mono", monospace; font-size: 12px; letter-spacing: .08em; color: #607783; margin-bottom: 6px; }
.message-text { margin: 0; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.classroom-hint, .classroom-notice { color: #536876; line-height: 1.6; }
.classroom-notice { color: #a13d36; }
@media (max-width: 600px) {
  .classroom-heading { flex-direction: column; gap: 8px; }
}
</style>
