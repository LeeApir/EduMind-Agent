<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { NButton } from "naive-ui";

import { LearningRequestError, errorFromPayload, type GoalCandidate } from "./api/learningSessions";
import { readHybridOperation, watchHybridOperation } from "./api/hybridReview";
import TeachingNodeSummary from "./components/TeachingNodeSummary.vue";
import type { TeachingBindingStatus, TeachingContext } from "./api/teachingContext";
import { ensureProfileSession } from "./api/profile";
import LearningProgressPanel, {
  type PublishedResource,
  type ReviewState,
} from "./components/LearningProgressPanel.vue";
import ProfileCard from "./components/ProfileCard.vue";
import PublishedLearningWorkspace from "./components/PublishedLearningWorkspace.vue";
import LearningPathPanel from "./components/LearningPathPanel.vue";
import KnowledgeExplorer from "./components/KnowledgeExplorer.vue";
import AnimationPanel from "./components/AnimationPanel.vue";
import ClassroomPanel from "./components/ClassroomPanel.vue";
import DebatePanel from "./components/DebatePanel.vue";
import LearningControlsPanel from "./components/LearningControlsPanel.vue";
import NotesDownload from "./components/NotesDownload.vue";
import { ClassroomSpeechError, controlClassroom, loadClassroom, type LearningResourceType } from "./api/classroom";

interface Resource extends PublishedResource {
  content: Record<string, unknown>;
  review_status: "passed";
}

interface LearningUnitPayload {
  teaching_context?: TeachingContext | null;
  binding_status?: TeachingBindingStatus;
  publication_version?: number;
  approval_source?: string;
  scenes: Array<{
    id?: string;
    scene_key?: string;
    version?: number;
    is_current?: boolean;
    resources: Resource[];
  }>;
  knowledge_node_id?: string | null;
  path_target_node_id?: string | null;
}

interface SceneVersion {
  id: string;
  sceneKey: string;
  version: number;
  isCurrent: boolean;
  resources: Resource[];
}

const teachingContext = ref<TeachingContext | null>(null);
const publishedTeachingContext = ref<TeachingContext | null>(null);
const bindingStatus = ref<TeachingBindingStatus>(null);
const requestState = ref<"idle" | "loading" | "error">("idle");
const requestError = ref("");
const temporaryText = ref("");
const reviewState = ref<ReviewState>("idle");
const scenes = ref<SceneVersion[]>([]);
const selectedSceneId = ref("");
const learningUnitId = ref("");
const animationNodeId = ref("");
const classroomRefreshToken = ref(0);
const debateActive = ref(false);
const operationId = ref("");
const csrfToken = ref("");
const profileRefreshToken = ref(0);
const pathTargetNodeId = ref("");
const pathRefreshToken = ref(0);
const restoringUnit = ref(false);
const restoreUnitError = ref("");
const generationPhase = ref("");
const goalCandidates = ref<GoalCandidate[]>([]);
const clarificationReason = ref("");
const approvalSource = ref("");
const publicationVersion = ref<number | undefined>();
let stopReviewWatch: (() => void) | undefined;
const phaseLabel = computed(() => ({ planning: "正在准备教学计划", generating: "正在生成场景内容",
  reviewing: "正在审核内容", consistency_check: "正在核对整堂课", awaiting_human: "等待人工复核",
  publishing: "正在发布正式课程" })[generationPhase.value] ?? "");
onBeforeUnmount(() => { stopReviewWatch?.(); learningGeneration += 1; });
let learningGeneration = 0;
let pendingResourceSelection: {
  signature: string;
  key: string;
  revision: number;
} | null = null;
const selectedScene = computed(() => scenes.value.find((scene) => scene.id === selectedSceneId.value));
const resources = computed<Resource[]>(() => publicationVersion.value
  ? scenes.value.flatMap((scene) => scene.resources) : selectedScene.value?.resources ?? []);
const emit = defineEmits<{ courseActive: [active: boolean] }>();
watch(() => resources.value.length > 0, active => emit('courseActive', active));
const animationSceneVersion = computed(() => selectedScene.value?.version ?? 0);
const classroomSceneVersion = computed(() => scenes.value.find((scene) => scene.isCurrent && ["intro", "explanation"].includes(scene.sceneKey))?.version ?? animationSceneVersion.value);
const publishedResources = computed<PublishedResource[]>(() =>
  resources.value.map(({ id, type, version }) => ({ id, type, version })),
);

function selectionStorageKey(unitId: string): string { return `edumind:scene-selection:${unitId}`; }
function selectScene(sceneId: string): void {
  if (!scenes.value.some((scene) => scene.id === sceneId)) return;
  selectedSceneId.value = sceneId;
  try { sessionStorage.setItem(selectionStorageKey(learningUnitId.value), sceneId); } catch { /* Optional. */ }
}

async function retryLearning(): Promise<void> {
  if (requestState.value === "loading") return;
  requestError.value = "";
  if (operationId.value) {
    const generation = learningGeneration;
    requestState.value = "loading";
    try {
      await ensureSession();
      await recoverPublishedOperation(generation);
      if (generation === learningGeneration) requestState.value = "idle";
    } catch (error) {
      if (generation !== learningGeneration) return;
      requestError.value = error instanceof Error ? error.message : "恢复失败，请再次重试。";
      requestState.value = "error";
    }
    return;
  }
}

async function ensureSession(): Promise<string> {
  if (csrfToken.value) return csrfToken.value;
  csrfToken.value = await ensureProfileSession();
  return csrfToken.value;
}

async function recoverPublishedOperation(generation: number): Promise<void> {
  const recoveringOperationId = operationId.value;
  if (!recoveringOperationId) throw new Error("缺少操作标识，请恢复原请求。");
  const payload = await readHybridOperation(recoveringOperationId);
  if (generation !== learningGeneration) return;
  teachingContext.value = payload.teaching_context ?? null;
  bindingStatus.value = payload.binding_status ?? null;
  const unitId = stringValue(payload.learning_unit_id);
  if (payload.id !== recoveringOperationId) throw new Error("原请求状态无效，请再次重试恢复。");
  if ((payload.status === "published" || payload.status === "completed") && unitId) {
    stopReviewWatch?.();
    await loadPublishedUnit(unitId, generation, undefined, payload.publication_version ?? undefined);
    try { sessionStorage.removeItem("edumind:last-learning-operation"); } catch { /* Optional. */ }
    return;
  }
  if (payload.status === "awaiting_human") {
    reviewState.value = "awaiting_human";
    generationPhase.value = "awaiting_human";
    temporaryText.value = "";
    stopReviewWatch?.();
    stopReviewWatch = watchHybridOperation({ id: recoveringOperationId,
      onUpdate: async (state) => {
        if (generation !== learningGeneration || operationId.value !== state.id) return;
        if ((state.status === "completed" || state.status === "published") && state.learning_unit_id) {
          await loadPublishedUnit(state.learning_unit_id, generation, undefined, state.publication_version ?? undefined);
        } else if (["failed", "canceled", "rejected"].includes(state.status)) {
          generationPhase.value = "";
          reviewState.value = "rejected";
          requestError.value = "本次课程未发布，已有课程仍可学习。";
        }
      }, onError: () => { if (generation === learningGeneration) requestError.value = "状态查询已暂停，可手动刷新；不会重复生成。"; },
    });
    return;
  }
  if (payload.status === "failed" || payload.status === "canceled" || payload.status === "rejected") {
    generationPhase.value = "";
    temporaryText.value = "";
    if (payload.error?.code === "GOAL_CLARIFICATION_REQUIRED") {
      const failure = errorFromPayload(payload.error);
      goalCandidates.value = failure.candidates;
      clarificationReason.value = failure.reason ?? "unknown";
      throw failure;
    }
    if (payload.status === "rejected") {
      reviewState.value = "rejected";
      requestError.value = "本次课程未发布，已有课程仍可学习。";
      return;
    }
    throw new Error("原请求已失败或取消。可以从学习首页生成新课程。");
  }
  throw new Error("原请求尚未发布，可以重新读取状态。");
}

async function loadPublishedUnit(
  unitId = learningUnitId.value,
  expectedGeneration = learningGeneration,
  published?: { startedSelectionId: string; sceneKey: string; sceneVersion: number; publicationVersion?: number },
  exactPublicationVersion?: number,
): Promise<void> {
  if (!unitId) throw new Error("正式学习资源缺少单元标识，请重新开始。");
  const exactVersion = exactPublicationVersion ?? published?.publicationVersion;
  const response = await fetch(`/api/learning-units/${encodeURIComponent(unitId)}${exactVersion ? `?publication_version=${exactVersion}` : ""}`, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new LearningRequestError({ message: "正式资源暂时无法读取，请重试。" });
  }
  const payload = await response.json() as LearningUnitPayload;
  const loaded = payload.scenes.map((scene, index): SceneVersion => ({
    id: typeof scene.id === "string" ? scene.id : `legacy-${index}`,
    sceneKey: typeof scene.scene_key === "string" ? scene.scene_key : "intro",
    version: Number.isInteger(scene.version) ? scene.version as number : 0,
    isCurrent: scene.is_current !== false,
    resources: scene.resources.filter(isPublishedResource),
  })).filter((scene) => scene.resources.length);
  if (!loaded.length) throw new Error("正式学习资源为空，请重新开始。");
  if (expectedGeneration !== learningGeneration) return;
  let priorSelection = learningUnitId.value === unitId ? selectedSceneId.value : "";
  if (!priorSelection) {
    try { priorSelection = sessionStorage.getItem(selectionStorageKey(unitId)) ?? ""; } catch { /* Optional. */ }
  }
  const current = loaded.find((scene) => scene.isCurrent && ["intro", "explanation"].includes(scene.sceneKey))
    ?? loaded.find((scene) => scene.isCurrent) ?? loaded[0];
  const publishedScene = published && priorSelection === published.startedSelectionId
    ? loaded.find((scene) => scene.version === published.sceneVersion && scene.sceneKey === published.sceneKey)
    : undefined;
  const selected = publishedScene ?? loaded.find((scene) => scene.id === priorSelection) ?? current;
  learningUnitId.value = unitId;
  generationPhase.value = "";
  teachingContext.value = payload.teaching_context ?? null;
  bindingStatus.value = payload.binding_status ?? null;
  publishedTeachingContext.value = payload.teaching_context ?? null;
  publicationVersion.value = payload.publication_version;
  approvalSource.value = payload.approval_source ?? "";
  scenes.value = loaded;
  selectedSceneId.value = selected.id;
  try { sessionStorage.setItem(selectionStorageKey(unitId), selected.id); } catch { /* Optional. */ }
  animationNodeId.value = typeof payload.knowledge_node_id === "string" ? payload.knowledge_node_id : "";
  pathTargetNodeId.value = typeof payload.path_target_node_id === "string" ? payload.path_target_node_id : "";
  reviewState.value = "published";
  try {
    sessionStorage.setItem("edumind:last-learning-unit", unitId);
    if (payload.publication_version) sessionStorage.setItem(`edumind:publication:${unitId}`, String(payload.publication_version));
    else sessionStorage.removeItem(`edumind:publication:${unitId}`);
  } catch { /* Storage is optional; server state remains authoritative. */ }
}

async function handleScenePublished(startedSelectionId: string, sceneKey: string, sceneVersion: number, publishedVersion?: number): Promise<void> {
  const generation = learningGeneration;
  const unitId = learningUnitId.value;
  await loadPublishedUnit(unitId, generation, { startedSelectionId, sceneKey, sceneVersion, publicationVersion: publishedVersion });
  if (generation === learningGeneration) classroomRefreshToken.value += 1;
}

async function selectResource(type: LearningResourceType): Promise<void> {
  if (!selectedScene.value?.isCurrent || !learningUnitId.value || !csrfToken.value) return;
  const signature = `${learningUnitId.value}:${selectedScene.value.id}:${type}`;
  if (!pendingResourceSelection || pendingResourceSelection.signature !== signature) {
    const snapshot = await loadClassroom(learningUnitId.value);
    if (snapshot.scene_key !== selectedScene.value.sceneKey
      || snapshot.scene_version !== selectedScene.value.version) {
      throw new Error("课堂版本已更新，请刷新后选择资源。");
    }
    pendingResourceSelection = { signature, key: crypto.randomUUID(), revision: snapshot.revision };
  }
  try {
    await controlClassroom({
      unitId: learningUnitId.value, action: "select_resource", resourceType: type,
      revision: pendingResourceSelection.revision, csrfToken: csrfToken.value,
      idempotencyKey: pendingResourceSelection.key,
    });
    pendingResourceSelection = null;
    classroomRefreshToken.value += 1;
  } catch (error) {
    if (error instanceof ClassroomSpeechError && !error.retryable) {
      pendingResourceSelection = null;
    }
    throw error;
  }
}

async function restoreRecentUnit(): Promise<void> {
  let unitId = "";
  try { unitId = sessionStorage.getItem("edumind:last-learning-unit") ?? ""; } catch { return; }
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(unitId)) return;
  const token = learningGeneration;
  restoringUnit.value = true;
  restoreUnitError.value = "";
  try {
    await ensureSession();
    const savedVersion = Number(sessionStorage.getItem(`edumind:publication:${unitId}`));
    await loadPublishedUnit(unitId, token, undefined, Number.isSafeInteger(savedVersion) && savedVersion > 0 ? savedVersion : undefined);
  } catch {
    if (token === learningGeneration) restoreUnitError.value = "上次学习资源暂时无法读取。可以重试读取。";
  } finally {
    if (token === learningGeneration) restoringUnit.value = false;
  }
}
onMounted(async () => {
  await restoreRecentUnit();
  let saved = "";
  try { saved = sessionStorage.getItem("edumind:last-learning-operation") ?? ""; } catch { /* Optional. */ }
  if (!/^[A-Za-z0-9_-]{4,128}$/.test(saved)) return;
  operationId.value = saved;
  try { await ensureSession(); await recoverPublishedOperation(learningGeneration); } catch (error) { requestState.value = "error"; requestError.value = error instanceof Error ? error.message : "原记录暂时无法读取。"; }
});

function handleQuizSubmitted(): void {
  profileRefreshToken.value += 1;
  pathRefreshToken.value += 1;
}

function isPublishedResource(value: Resource): value is Resource {
  return ["explanation", "code", "exercise"].includes(value.type)
    && typeof value.id === "string" && Number.isInteger(value.version) && value.version >= 1
    && value.review_status === "passed"
    && Boolean(value.content)
    && typeof value.content === "object";
}

function stringValue(value: unknown): string {
  return typeof value === "string" ? value : "";
}
</script>

<template>
  <main class="learning-desk">
    <header class="masthead">
      <p class="eyebrow">
        EDUMIND / 数据结构
      </p>
      <span class="session-mark">从一句话开始</span>
    </header>
    <section
      class="lesson-prompt"
      aria-labelledby="page-title"
    >
      <div
        class="node-orbit"
        aria-hidden="true"
      >
        <i /><i /><i /><i />
      </div>
      <p class="chapter">
        学习入口
      </p>
      <h1 id="page-title">
        原学习记录
      </h1>
    </section>
    <TeachingNodeSummary
      :context="teachingContext"
      :binding-status="bindingStatus"
    />
    <aside
      v-if="requestState === 'loading'"
      class="next-state"
      aria-live="polite"
      data-testid="loading-state"
    >
      正在读取原学习记录…
    </aside>
    <aside
      v-else-if="requestState === 'error'"
      class="next-state error-state"
      aria-live="assertive"
    >
      {{ requestError }}
      <div
        v-if="clarificationReason"
        data-testid="goal-clarification"
      >
        <p>原请求中的目标澄清选项：</p>
        <ul>
          <li
            v-for="candidate in goalCandidates"
            :key="candidate.id"
          >
            {{ candidate.name }}
          </li>
        </ul>
      </div>
      <NButton
        v-if="operationId"
        size="small"
        @click="retryLearning"
      >
        重试恢复原请求
      </NButton>
    </aside>
    <LearningProgressPanel
      :phase-label="phaseLabel"
      :approval-source="approvalSource"
      :temporary-text="temporaryText"
      :review-state="reviewState"
      :published-resources="publishedResources"
      :reload-published="reviewState === 'awaiting_human' ? () => recoverPublishedOperation(learningGeneration) : learningUnitId ? loadPublishedUnit : undefined"
    />
    <DebatePanel
      v-if="resources.length && learningUnitId && csrfToken"
      :unit-id="learningUnitId"
      :csrf-token="csrfToken"
      :refresh-token="classroomRefreshToken"
      @active="debateActive = $event"
      @changed="classroomRefreshToken += 1"
      @profile-changed="profileRefreshToken += 1"
    />
    <div v-show="!debateActive">
      <aside
        v-if="resources.length && publishedTeachingContext && publishedTeachingContext !== teachingContext"
        data-testid="previous-teaching-scope"
      >
        <p>下方仍为此前已发布课程：{{ publishedTeachingContext.segment_goal }}。本次请求发布前保留该版本。</p>
      </aside>
      <PublishedLearningWorkspace
        v-if="resources.length"
        :key="selectedSceneId"
        :resources="resources"
        :csrf-token="csrfToken"
        :select-resource="selectResource"
        @quiz-submitted="handleQuizSubmitted"
      />
      <NotesDownload
        v-if="resources.length && learningUnitId"
        :unit-id="learningUnitId"
        :current="Boolean(selectedScene?.isCurrent)"
      />
      <LearningControlsPanel
        v-if="resources.length && learningUnitId && csrfToken"
        :unit-id="learningUnitId"
        :csrf-token="csrfToken"
        :scenes="scenes"
        :selected-scene-id="selectedSceneId"
        @select-scene="selectScene"
        @scene-changed="handleScenePublished"
        @classroom-changed="classroomRefreshToken += 1"
      />
      <AnimationPanel
        v-if="resources.length && learningUnitId && animationSceneVersion >= 1"
        :dynamic-enabled="true"
        :unit-id="learningUnitId"
        :node-id="animationNodeId"
        :scene-version="animationSceneVersion"
        :scene-id="selectedSceneId"
        :scene-key="selectedScene?.sceneKey"
        :csrf-token="csrfToken"
      />
      <ClassroomPanel
        v-if="resources.length && learningUnitId && csrfToken"
        :unit-id="learningUnitId"
        :csrf-token="csrfToken"
        :scene-version="classroomSceneVersion"
        :refresh-token="classroomRefreshToken"
      />
    </div>
    <p
      v-if="restoringUnit"
      role="status"
    >
      正在恢复上次已审核的学习资源…
    </p>
    <section
      v-if="restoreUnitError"
      role="alert"
    >
      <p>{{ restoreUnitError }}</p>
      <NButton @click="restoreRecentUnit">
        重新读取上次学习
      </NButton>
    </section>
    <KnowledgeExplorer
      v-if="csrfToken"
      :csrf-token="csrfToken"
      :can-plan="Boolean(learningUnitId)"
      :current-node-id="animationNodeId"
      :refresh-token="pathRefreshToken"
    />
    <LearningPathPanel
      v-if="pathTargetNodeId"
      :target-node-id="pathTargetNodeId"
      :csrf-token="csrfToken"
      :refresh-token="pathRefreshToken"
    />
    <ProfileCard :refresh-token="profileRefreshToken" />
  </main>
</template>
