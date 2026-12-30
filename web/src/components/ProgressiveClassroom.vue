<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { readLibraryCourse } from '../api/courseLibrary';
import { FreeCourseError, readStored, writeStored, type GeneratedClassroom } from '../api/freeCourses';
import { readClassroomProgress, resumeCourseGenerationJob, savedCourseCommand, type ClassroomProgress } from '../api/courseGenerationJobs';
import { needsAccountBinding, automaticHint, recoverySummary, needsCostConsent, awaitingResult, generationFailure, generationLabels, generationPhases, canContinue, continuationHint } from '../lessons/generationStatus';
import CourseClassroomPlayer from './CourseClassroomPlayer.vue';
import AccountContinuation from './AccountContinuation.vue';
import CourseHandout from './CourseHandout.vue';
import WorkspaceState from './WorkspaceState.vue';
import CourseAnalysis from './CourseAnalysis.vue';
import type { MaterialCue } from '../lessons/analysisNavigation';
import GeneratedCourseNav from './GeneratedCourseNav.vue';
import GeneratedCoursePractice from './GeneratedCoursePractice.vue';
import type { MaterialTarget } from '../lessons/quizMaterials';
import { useLearningPosition } from '../lessons/learningPosition';
import type { LessonView } from './LessonTabs.vue';
import { readSession } from '../api/auth';
import { ensureCatalogSession } from '../api/catalog';
import { coursePositions, readGeneratedPosition, saveGeneratedPosition, saveBookmark } from '../lessons/bookmark';
import { fixedClassroomJob, followSnapshot, watchSnapshotReconnect } from '../lessons/courseSnapshots';

const props = defineProps<{ view?: LessonView; initial: ClassroomProgress; owner: string; targetCue?: MaterialCue }>();
const emit = defineEmits<{ home: []; view: [view: LessonView]; material: [target: MaterialTarget, submission: string, question: string] }>();
const view = computed(() => props.view ?? 'classroom');
const playingView = computed(() => view.value === 'classroom');
const reading = computed(() => view.value === 'reading');
const classroomOpened = ref(playingView.value);

const current = shallowRef(props.initial);
const initialJob = props.initial.job;
const positions = coursePositions(props.owner, initialJob.course_id, initialJob.job_id);
const linked = ref<string>();
const chapter = ref<number>();
watch(reading, visible => {
  if (!visible) {
    linked.value = undefined;
    chapter.value = undefined;
  }
});
const remembered = readGeneratedPosition(props.owner, initialJob.course_id, initialJob.job_id);
const rememberedIndex = initialJob.progress?.scenes.findIndex(scene => scene.id === remembered) ?? 0;
const index = ref(Math.max(0, Math.min(rememberedIndex, (props.initial.classroom?.scenes?.length ?? 0) - 1)));
const directory = ref(false);
const directoryMenu = ref<HTMLElement>();
const directoryToggle = ref<HTMLButtonElement>();
const classroom = ref<HTMLElement>();
const player = ref<InstanceType<typeof CourseClassroomPlayer>>();
const widgetFailed = ref(false);
const widgetFailureReason = ref("");
function failWidget(reason?: string) {
  widgetFailureReason.value = reason ?? "";
  playback.value = undefined;
  autoPlay.value = false;
  widgetFailed.value = true;
}
const fullscreen = ref(false);
const fullscreenError = ref('');
const playback = shallowRef<{ mode: string; label: string; captions: boolean; restored: boolean }>();
const captions = ref(true);
const autoPlay = ref(false);
const readError = ref('');
const forbidden = ref(false);
const resuming = ref(false);
const feedback = ref('');
const refreshing = ref(false);
const needsConfirmation = ref(false);
const resumeAllowed = ref(false);
const resumeHint = ref('');
let eligibilityRead: AbortController | undefined;
let pendingRead: Promise<void> | undefined;
let acknowledgedRevision: number | undefined;
const resumeSlot = `edumind:classroom:resume:${props.owner}:${initialJob.job_id}`;
let pendingCommand = savedCourseCommand(readStored(resumeSlot));
const pendingBinding = ref(Boolean(pendingCommand?.permission));
const abort = new AbortController();
let timer: ReturnType<typeof setTimeout> | undefined;
let stopReconnect: (() => void) | undefined;

const job = computed(() => current.value.job);
const costDialog = ref<HTMLDialogElement>();
const summary = computed(() => recoverySummary(job.value));
const recovering = computed(() => active.value && job.value.auto_recovering === true);
const jobLabel = computed(() => {
  if (job.value.continuation && job.value.status === 'failed') return '生成已暂停';
  return awaitingResult(job.value) ? '结果待核实' : generationLabels[job.value.status];
});
const canResume = computed(() => !pendingBinding.value && resumeAllowed.value && canContinue(job.value) && !needsConfirmation.value);
const canBind = computed(() => !pendingCommand && !needsConfirmation.value && resumeAllowed.value && needsAccountBinding(job.value));

const displayTitle = ref('');
async function checkResume(readTitle = false) {
  if (!readTitle && job.value.status !== 'failed') return false;
  eligibilityRead?.abort();
  resumeAllowed.value = false;
  resumeHint.value = '';
  const current = eligibilityRead = new AbortController();
  try {
    const card = await readLibraryCourse(job.value.course_id, AbortSignal.any([current.signal, requestSignal()]));
    if (current.signal.aborted || abort.signal.aborted) return false;
    displayTitle.value = card.display_title;
    if (!canContinue(job.value) && !needsAccountBinding(job.value)) return false;
    const currentCard = needsAccountBinding(job.value) ? card.resume_reason === null
      : card.resume_reason !== 'paused' && card.resume_reason !== 'not_safe';
    resumeAllowed.value = currentCard && card.actions.includes('resume_generation');
    if (card.resume_reason === 'paused') resumeHint.value = '当前生成服务已暂停。';
    else if (!resumeAllowed.value) resumeHint.value = '当前无法安全继续生成。';
    return resumeAllowed.value;
  } catch (error) {
    if (current.signal.aborted || abort.signal.aborted) return false;
    if (job.value.continuation && error instanceof FreeCourseError && [401, 403, 404].includes(error.status)) {
      cancelCost();
      forbidden.value = true;
      readError.value = '课程不存在，或当前身份无权访问。';
    } else if (canContinue(job.value) || needsAccountBinding(job.value)) resumeHint.value = '暂时无法核对续做权限，请重新读取进度。';
    return false;
  }
}
const artifact = computed(() => current.value.classroom);
const outlines = computed(() => job.value.progress?.scenes ?? []);
const ready = computed(() => artifact.value?.scenes ?? []);
const pauseHint = computed(() => {
  const saved = ready.value.length ? '已保存内容可继续学习。' : '';
  if (resumeHint.value) return resumeHint.value + saved;
  if (!resumeAllowed.value && canContinue(job.value)) return '正在核对续做权限。';
  return job.value.continuation ? saved : continuationHint(job.value, ready.value.length);
});
const selected = computed(() => outlines.value[index.value]);
const playable = computed(() => ready.value[index.value]);
const classroomPosition = useLearningPosition(() => playingView.value && job.value.status === 'succeeded'
  ? { owner: props.owner, course: job.value.course_id } : undefined, 'classroom');
const requestedScene = computed(() => props.targetCue?.locator.kind === 'classroom'
  ? props.targetCue.locator : undefined);
const missingScene = computed(() => requestedScene.value && !ready.value.some(s => s.id === requestedScene.value?.scene));
let choseScene = false;
watch([requestedScene, ready], ([cue]) => {
  if (!cue) return;
  const next = ready.value.findIndex(scene => scene.id === cue.scene);
  if (next >= 0) selectScene(next);
}, { immediate: true });
const linkedSpeech = computed(() => {
  const cue = requestedScene.value;
  return cue && cue.scene === playable.value?.id && cue.speech_id
    ? { id: cue.speech_id, elapsed: cue.speech_elapsed_ms ?? 0 } : undefined;
});
watch([playingView, () => job.value.status], async ([visible, status]) => {
  if (!visible || status !== 'succeeded') return;
  const remote = await classroomPosition.latest();
  if (!playingView.value || choseScene || requestedScene.value || remembered || remote?.kind !== 'classroom') return;
  const next = ready.value.findIndex(scene => scene.id === remote.scene);
  if (next >= 0) selectScene(next);
}, { immediate: true });
watch([selected, playable], ([scene, accessible]) => {
  if (scene && accessible?.outlineId === scene.id) {
    saveGeneratedPosition(props.owner, job.value.course_id, job.value.job_id, scene.id);
  }
}, { immediate: true });
const active = computed(() => ['queued', 'running'].includes(job.value.status));
const title = computed(() => artifact.value?.title ?? job.value.goal);
const failure = computed(() => generationFailure(job.value));
const displayed = shallowRef<GeneratedClassroom>();
const remountOnReading = computed(() => {
  const scene = displayed.value?.scenes?.[0];
  return scene?.type === 'interactive' && ['game', 'visualization3d', 'procedural-skill'].includes(scene.content.widgetType);
});
function showScene() {
  const scene = ready.value[index.value];
  const plan = artifact.value;
  if (!scene || !plan) {
    displayed.value = undefined;
    playback.value = undefined;
    return;
  }
  // Once admitted, scene versions are immutable. Keep the same iframe and
  // scene object while polling updates the rest of the course.
  if (displayed.value?.scenes?.[0]?.id === scene.id) return;
  playback.value = undefined;
  displayed.value = { title: plan.title, language_directive: plan.language_directive,
    outlines: [plan.outlines![index.value]!], scenes: [scene] };
}
watch([ready, index], showScene, { immediate: true });
function stateAt(order: number) {
  if (order <= ready.value.length) return order === index.value + 1 ? '正在学习' : '已就绪';
  if (job.value.progress?.issues?.some(issue => issue.order === order)) return '暂不支持';
  if (job.value.progress?.scene_order === order) {
    if (job.value.status === 'failed') return jobLabel.value;
    if (job.value.status === 'running') return '生成中';
  }
  return '等待生成';
}
function selectScene(next: number, play = false) {
  choseScene = true;
  if (next < 0 || next >= outlines.value.length || next === index.value) return;
  autoPlay.value = play;
  widgetFailed.value = false;
  index.value = next;
}
function openMaterial(target: MaterialTarget, submission: string, question: string) {
  const next = ready.value.findIndex(scene => scene.id === target.scene);
  if (next < 0) return;
  chapter.value = target.chapter;
  if (!target.chapter) selectScene(next);
  emit('material', target, submission, question);
}
function openView(next: LessonView) {
  chapter.value = undefined;
  if (next === view.value) return;
  linked.value = next === 'reading' && playingView.value ? selected.value?.id : undefined;
  emit('view', next);
}
function sceneFinished() {
  if (selected.value) positions.saveSpeech(selected.value.id, null);
  if (!playingView.value) return;
  if (ready.value[index.value]?.type === 'slide') selectScene(index.value + 1, true);
}
function updatePlayback(state: NonNullable<typeof playback.value>) {
  const scene = displayed.value?.scenes?.[0];
  if (playingView.value && scene && !state.restored && state.mode === 'playing' && playback.value?.mode !== 'playing') {
    choseScene = true;
    classroomPosition.record({ action: 'scene_playback', locator: { kind: 'classroom', scene: scene.id } });
  }
  playback.value = state;
  captions.value = state.captions;
  if (!playingView.value && state.mode === 'playing') player.value?.command('edumind:pause');
}
watch(playingView, visible => {
  if (visible) {
    classroomOpened.value = true;
    linked.value = undefined;
    void refresh();
  }
  if (!visible) {
    cancelCost();
    directory.value = false;
    player.value?.command('edumind:pause');
    if (remountOnReading.value) autoPlay.value = false;
  }
});
function navigateScene(direction: 'previous' | 'next') {
  selectScene(index.value + (direction === 'previous' ? -1 : 1));
}
function handleKeyboard(event: KeyboardEvent) {
  if (costDialog.value?.open || !playingView.value || forbidden.value || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey
    || (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable], video, audio, [role=slider], [role=radio]'))) return;
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    navigateScene(event.key === 'ArrowLeft' ? 'previous' : 'next');
  } else if (event.key === ' ' && !event.shiftKey
    && !(event.target instanceof Element && event.target.closest('button, a, summary'))) {
    event.preventDefault();
    player.value?.command('edumind:toggle-playback');
  }
}
function syncFullscreen() {
  fullscreen.value = document.fullscreenElement === classroom.value;
}
async function toggleFullscreen() {
  fullscreenError.value = '';
  try {
    if (fullscreen.value) await document.exitFullscreen();
    else await classroom.value?.requestFullscreen();
  } catch {
    fullscreenError.value = '暂时无法切换全屏，请重试。';
  }
}

function acceptProgress(latest: ClassroomProgress) {
  if (latest.job.course_id !== job.value.course_id || latest.job.job_id !== job.value.job_id
    || (artifact.value && JSON.stringify(latest.classroom?.outlines) !== JSON.stringify(artifact.value.outlines))
    || ready.value.some((scene, i) => JSON.stringify(latest.classroom?.scenes?.[i]) !== JSON.stringify(scene))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  current.value = latest;
}
function requestSignal() {
  return AbortSignal.any([abort.signal, AbortSignal.timeout(15000)]);
}
function scheduleRefresh() {
  if (abort.signal.aborted || resuming.value || forbidden.value) return;
  clearTimeout(timer);
  const cooling = job.value.status === 'failed' && (job.value.resume_blocker === 'RETRY_AFTER'
    || ['protection_wait', 'capacity_busy', 'provider_cooling', 'retry_backoff'].includes(job.value.continuation?.reason ?? ''));
  if (active.value || cooling || readError.value) {
    timer = setTimeout(() => refresh(), cooling ? 10000 : readError.value ? 3000 : 1000);
  }
}
function refresh(manual = false) {
  if (resuming.value || abort.signal.aborted || forbidden.value) return;
  if (pendingRead) return pendingRead;
  pendingRead = loadProgress(manual).finally(() => { pendingRead = undefined; });
  return pendingRead;
}
async function loadProgress(manual: boolean) {
  clearTimeout(timer);
  refreshing.value = true;
  feedback.value = '';
  readError.value = '';
  try {
    const latest = await followSnapshot(current.value,
      () => readClassroomProgress(job.value.course_id, requestSignal()),
      value => value.job, value => [fixedClassroomJob(value.job), value.classroom]);
    if (abort.signal.aborted) return;
    if (!latest || (acknowledgedRevision !== undefined
      && (latest.job.revision ?? -1) < acknowledgedRevision)) {
      throw new FreeCourseError(502, 'STALE_RESPONSE');
    }
    if (latest.job.revision !== job.value.revision || !canContinue(latest.job)
      || JSON.stringify(latest.job.continuation) !== JSON.stringify(job.value.continuation)) cancelCost();
    acceptProgress(latest);
    if (pendingCommand && pendingCommand.revision !== (job.value.revision ?? undefined)) {
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(resumeSlot, null);
    }
    acknowledgedRevision = undefined;
    needsConfirmation.value = false;
    if (!resuming.value) await checkResume();
    if (manual && !resuming.value) feedback.value = '已读取最新进度。';
  } catch (error) {
    if (abort.signal.aborted) return;
    needsConfirmation.value = true;
    cancelCost();
    forbidden.value = error instanceof FreeCourseError && [401, 403, 404].includes(error.status);
    readError.value = error instanceof FreeCourseError && error.code === 'CLIENT_UPGRADE_REQUIRED'
      ? '请重新打开页面以更新课堂。' : forbidden.value ? '课程不存在，或当前身份无权访问。' : '暂时无法刷新生成进度。';
  } finally {
    refreshing.value = false;
    scheduleRefresh();
  }
}
let costRequested = false;
function cancelCost() {
  costRequested = false;
  costDialog.value?.close?.();
}
function requestResume() {
  if (resuming.value || !canResume.value || costRequested) return;
  if (!needsCostConsent(job.value)) return resume(false);
  costRequested = true;
  costDialog.value?.showModal?.();
}
function confirmCost() {
  if (!costRequested) return;
  cancelCost();
  void resume(true);
}
async function resume(acceptCost: boolean, permission?: string) {
  if (resuming.value || !(permission ? canBind.value : canResume.value)) return;
  const revision = job.value.revision;
  const step = JSON.stringify(job.value.continuation?.next);
  resuming.value = true;
  feedback.value = '';
  clearTimeout(timer);
  // Read the latest protocol and revision before sending an explicit command.
  if (pendingRead) await pendingRead;
  else await loadProgress(false);
  if (abort.signal.aborted || readError.value || !(permission ? needsAccountBinding(job.value) : canContinue(job.value)) || !playingView.value
    || revision !== job.value.revision || step !== JSON.stringify(job.value.continuation?.next)
    || acceptCost !== needsCostConsent(job.value)) {
    resuming.value = false;
    feedback.value = '进度已变化或无法确认，本次没有提交。';
    if (!abort.signal.aborted && !readError.value) await checkResume();
    scheduleRefresh();
    return;
  }
  try {
    const identity = await (permission ? readSession(requestSignal()) : ensureCatalogSession());
    if (abort.signal.aborted) return;
    if (identity.owner !== props.owner || (permission && 'guest' in identity && identity.guest))
      throw new FreeCourseError(403, 'IDENTITY_CHANGED');
    if (!await checkResume() || abort.signal.aborted || !playingView.value) {
      feedback.value = '未提交续做。';
      return;
    }
    if (pendingCommand && pendingCommand.revision !== (job.value.revision ?? undefined)) {
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(resumeSlot, null);
      feedback.value = '课程进度已变化，请重新确认后再续做。';
      return;
    }
    if (pendingCommand?.permission || (permission && pendingCommand)) {
      feedback.value = '上次续做结果待核实，请重新读取进度。';
      return;
    }
    pendingCommand ??= { key: crypto.randomUUID(), revision: job.value.revision ?? undefined, permission };
    pendingBinding.value = Boolean(permission);
    writeStored(resumeSlot, pendingCommand);
    const latest = await resumeCourseGenerationJob(
      job.value.course_id, identity.csrf, pendingCommand.key, requestSignal(), pendingCommand.revision, acceptCost, permission,
    );
    if (abort.signal.aborted) return;
    if (latest.job_id !== job.value.job_id) throw new FreeCourseError(502, 'INVALID_RESPONSE');
    acknowledgedRevision = latest.revision ?? undefined;
    needsConfirmation.value = true;
    feedback.value = '已提交续做，正在读取最新进度。';
    pendingCommand = undefined;
    pendingBinding.value = false;
    try { sessionStorage.removeItem(resumeSlot); } catch { /* Optional browser storage. */ }
  } catch (error) {
    if (abort.signal.aborted) return;
    if (error instanceof FreeCourseError && error.status === 409) {
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(resumeSlot, null);
    }
    if (error instanceof FreeCourseError && [401, 403, 404].includes(error.status)) {
      forbidden.value = true;
      readError.value = '课程不存在，或当前身份无权访问。';
      return;
    }
    needsConfirmation.value = true;
    readError.value = error instanceof FreeCourseError && error.status === 409
      ? '当前未能继续生成，请重新读取进度。'
      : '无法确认是否已提交，请检查连接并重新读取进度。';
    timer = setTimeout(() => refresh(), 3000);
    return;
  } finally {
    resuming.value = false;
  }
  await refresh();
  if (readError.value) feedback.value = '续做已提交，进度尚未确认。';
  else if (job.value.status === 'queued') feedback.value = '已受理，正在排队。';
  else if (job.value.status === 'failed') feedback.value = '已读取续做后的进度。';
}
function reconnect() { if (!resuming.value && !forbidden.value) void refresh(); }
function closeDirectoryOutside(event: PointerEvent) {
  if (event.target instanceof Node
    && !directoryMenu.value?.contains(event.target)
    && !directoryToggle.value?.contains(event.target)) directory.value = false;
}
function closeDirectoryOnFrameFocus() {
  // A click directly into the nested simulation can move focus from the
  // outer toolbar to the frame without the inner document receiving a blur.
  setTimeout(() => {
    const target = document.activeElement;
    if (target instanceof HTMLIFrameElement && classroom.value?.contains(target)) directory.value = false;
  }, 0);
}
onMounted(() => {
  saveBookmark(props.owner, { course: job.value.course_id });
  stopReconnect = watchSnapshotReconnect(reconnect);
  window.addEventListener('keydown', handleKeyboard);
  window.addEventListener('blur', closeDirectoryOnFrameFocus);
  document.addEventListener('fullscreenchange', syncFullscreen);
  document.addEventListener('pointerdown', closeDirectoryOutside, true);
  void checkResume(true);
  scheduleRefresh();
});
onBeforeUnmount(() => {
  clearTimeout(timer);
  cancelCost();
  abort.abort();
  eligibilityRead?.abort();
  stopReconnect?.();
  window.removeEventListener('keydown', handleKeyboard);
  window.removeEventListener('blur', closeDirectoryOnFrameFocus);
  document.removeEventListener('fullscreenchange', syncFullscreen);
  document.removeEventListener('pointerdown', closeDirectoryOutside, true);
});
</script>

<template>
  <main
    ref="classroom"
    class="progressive-classroom"
    :class="{ 'progressive-classroom--document': !playingView && !reading }"
    @click.self="directory = false"
  >
    <WorkspaceState
      v-if="forbidden"
      kind="forbidden"
      :detail="readError"
    />
    <template v-else>
      <header
        class="progressive-header"
        @click.self="directory = false"
      >
        <button
          type="button"
          class="secondary"
          aria-label="返回我的学习"
          @click="emit('home')"
        >
          ←
        </button>
        <div class="course-title">
          <component
            :is="['practice', 'analysis'].includes(view) ? 'p' : 'h1'"
            class="course-title-label"
            :title="displayTitle || title"
          >
            {{ displayTitle || title }}
          </component>
          <p role="status">
            {{ jobLabel }} · 已完成 {{ ready.length }} / {{ outlines.length }} 幕
          </p>
        </div>
        <GeneratedCourseNav
          :view="view"
          :analysis-available="job.status === 'succeeded'"
          @select="openView"
        />
      </header>
      <CourseHandout
        v-if="reading"
        :course="job.course_id"
        :owner="owner"
        :title="title"
        :artifact="artifact"
        :status="job.status"
        :positions="positions"
        :linked="linked"
        :chapter="chapter"
        :target-cue="targetCue"
      />
      <CourseAnalysis
        v-if="view === 'analysis' && job.status === 'succeeded'"
        :course="job.course_id"
        :owner="owner"
      />
      <WorkspaceState
        v-else-if="view === 'analysis'"
        kind="empty"
        heading="课程分析暂不可用"
        detail="课堂完成后可以查看本课学习分析。"
      />
      <p
        v-if="missingScene"
        role="status"
      >
        原位置不可用，已打开课程。
      </p>
      <GeneratedCoursePractice
        v-if="view === 'practice'"
        :key="owner + ':' + job.course_id"
        :course="job.course_id"
        :owner="owner"
        :classroom="artifact"
        reading-available
        @material="openMaterial"
      />
      <p
        v-if="playingView && active && (recovering || summary) && !readError"
        class="generation-feedback"
        role="status"
      >
        {{ recovering ? automaticHint : '' }} {{ summary }}
      </p>
      <div
        v-if="playingView && job.status === 'failed'"
        role="alert"
        class="generation-notice"
      >
        <span v-if="job.continuation">{{ summary || '生成已暂停，请重新读取进度。' }}</span>
        <template v-else>
          <span v-if="job.progress?.scene_order">第 {{ job.progress.scene_order }} 幕「{{ outlines[job.progress.scene_order - 1]?.title }}」停止。 </span>{{ failure }}
        </template>
        <ul v-if="job.progress?.issues?.length">
          <li
            v-for="issue in job.progress.issues"
            :key="issue.order + issue.capability"
          >
            <template v-if="issue.capability === 'procedural-skill-required'">
              当前目标未生成操作练习幕，请明确需要练习的操作任务。
            </template>
            <template v-else-if="issue.capability === 'procedural-skill-outline-shape'">
              操作练习大纲需要 10–14 幕，并以任务说明幻灯片开始。
            </template>
            <template v-else>
              第 {{ issue.order }} 幕「{{ outlines[issue.order - 1]?.title }}」暂不支持这类互动内容。
            </template>
          </li>
        </ul>
        <p v-if="pauseHint && !resuming && !readError && !refreshing">
          {{ pauseHint }}
        </p>
        <p v-if="canResume && !needsCostConsent(job)">
          继续后遇到暂时故障会自动重试，可能重复计费。
        </p>
        <p v-if="pendingBinding">上次续做结果待核实，请重新读取进度。</p>
        <AccountContinuation
          v-if="canBind"
          :key="job.revision + ':' + needsCostConsent(job)"
          :cost-risk="needsCostConsent(job)"
          :owner="owner"
          purpose="classroom"
          :disabled="resuming || !playingView"
          :submit="permission => resume(needsCostConsent(job), permission)"
        />
        <dialog
          v-if="needsCostConsent(job)"
          ref="costDialog"
          class="cost-dialog"
          aria-labelledby="cost-title"
          @cancel.prevent="cancelCost"
        >
          <h2 id="cost-title">
            确认继续生成
          </h2>
          <p>{{ summary }}</p>
          <p>本轮遇到暂时故障会有限自动重试。取消将保留当前进度。</p>
          <button
            type="button"
            class="secondary"
            autofocus
            @click="cancelCost"
          >
            取消
          </button>
          <button
            type="button"
            class="primary"
            @click="confirmCost"
          >
            我接受重复计费风险并继续
          </button>
        </dialog>
        <button
          v-if="canResume || (job.continuation && job.continuation.reason !== 'authorization_required')"
          type="button"
          class="primary"
          :disabled="resuming || !canResume"
          @click="requestResume"
        >
          {{ resuming ? '正在继续生成…' : '继续生成' }}
        </button>
        <button
          type="button"
          class="secondary"
          :disabled="resuming || refreshing"
          @click="refresh(true)"
        >
          {{ refreshing ? '正在读取进度…' : '重新读取进度' }}
        </button>
        <p
          v-if="readError"
          role="status"
        >
          {{ readError }}
          <span v-if="ready.length">可以先学习已完成的前 {{ ready.length }} 幕。</span>
        </p>
      </div>
      <p
        v-if="feedback && playingView"
        role="status"
        class="generation-feedback"
      >
        {{ feedback }}
      </p>
      <div
        v-if="readError && view !== 'practice' && (reading || job.status !== 'failed')"
        role="alert"
        class="generation-notice"
      >
        {{ readError }} <button
          type="button"
          class="secondary"
          @click="refresh(true)"
        >
          重新读取
        </button>
      </div>
      <p
        v-if="fullscreenError"
        class="generation-notice"
        role="alert"
      >
        {{ fullscreenError }}
      </p>
      <section
        v-show="playingView"
        class="progressive-player"
      >
        <div
          class="progressive-stage"
          @click="directory = false"
        >
          <div
            v-if="widgetFailed"
            class="preparing-scene"
            role="alert"
          >
            <h2>本幕互动课件运行出错</h2>
            <p>{{ widgetFailureReason || "课件脚本未能正常运行。" }} 可以重新加载已保存的课件，或从目录选择其他幕。</p>
            <button
              class="secondary"
              @click="widgetFailed = false"
            >
              重新加载课件
            </button>
          </div>
          <CourseClassroomPlayer
            v-else-if="displayed && classroomOpened && (playingView || !remountOnReading)"
            ref="player"
            :key="displayed.scenes?.[0]?.id"
            :artifact="displayed"
            single-scene
            :code-execution="playingView"
            :auto-play="autoPlay && playingView"
            :resume="selected && !autoPlay ? linkedSpeech ?? positions.speech(selected.id) : undefined"
            :captions="captions"
            @speech="position => selected && positions.saveSpeech(selected.id, position)"
            @widget-error="failWidget"
            @finished="sceneFinished"
            @interact="directory = false"
            @navigate="navigateScene"
            @playback="updatePlayback"
          />
          <div
            v-else
            class="preparing-scene"
            role="status"
          >
            <h2>{{ selected?.title ?? (active ? '正在规划课程大纲' : '课堂尚未完成') }}</h2>
            <p>{{ selected ? stateAt(selected.order) : jobLabel }}</p>
            <p v-if="active && job.stage">
              {{ generationPhases[job.stage] }}
            </p>
          </div>
          <nav
            v-if="directory"
            ref="directoryMenu"
            aria-label="场景目录"
            class="progressive-directory"
            @click.stop
          >
            <h2>场景</h2>
            <p v-if="!outlines.length">
              正在准备大纲
            </p>
            <ol>
              <li
                v-for="scene in outlines"
                :key="scene.id"
              >
                <button
                  type="button"
                  :aria-current="index + 1 === scene.order ? 'step' : undefined"
                  @click="selectScene(scene.order - 1)"
                >
                  <span>{{ scene.order }}. {{ scene.title }}</span>
                  <small>{{ stateAt(scene.order) }}</small>
                </button>
              </li>
            </ol>
          </nav>
        </div>
        <footer class="progressive-navigation">
          <div class="navigation-group">
            <button
              ref="directoryToggle"
              type="button"
              class="toolbar-icon"
              aria-label="场景"
              title="场景"
              :aria-expanded="directory"
              @click="directory = !directory"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01" /></svg>
            </button>
            <span
              class="scene-counter"
              data-testid="counter"
            >{{ outlines.length ? index + 1 : 0 }} / {{ outlines.length }}</span>
          </div>
          <div class="navigation-group navigation-center">
            <button
              type="button"
              class="page-button"
              aria-label="上一页"
              data-testid="previous"
              :disabled="index === 0"
              @click="selectScene(index - 1)"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><path d="m15 6-6 6 6 6" /></svg><span>上一页</span>
            </button>
            <button
              type="button"
              class="play-button"
              data-testid="play-toggle"
              :data-mode="playback?.mode ?? 'idle'"
              :aria-label="playback?.label ?? '播放'"
              :title="playback?.label ?? '播放'"
              :disabled="!playback"
              @click="player?.command('edumind:toggle-playback')"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path
                  v-if="playback?.mode === 'playing'"
                  d="M8 5v14M16 5v14"
                />
                <path
                  v-else
                  class="play-icon"
                  d="m9 5 11 7-11 7z"
                />
              </svg>
            </button>
            <button
              type="button"
              class="page-button"
              aria-label="下一页"
              data-testid="next"
              :disabled="index + 1 >= outlines.length"
              @click="selectScene(index + 1)"
            >
              <span>下一页</span><svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><path d="m9 6 6 6-6 6" /></svg>
            </button>
          </div>
          <div class="navigation-group navigation-end">
            <button
              type="button"
              class="toolbar-icon"
              aria-label="字幕"
              title="字幕"
              data-testid="captions-toggle"
              :aria-pressed="captions"
              :disabled="!playback"
              @click="player?.command('edumind:toggle-captions')"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><rect
                x="3"
                y="5"
                width="18"
                height="14"
                rx="2"
              /><path d="M10 10H7v4h3m7-4h-3v4h3" /></svg>
            </button>
            <button
              type="button"
              class="toolbar-icon"
              :aria-label="fullscreen ? '退出全屏' : '全屏'"
              :title="fullscreen ? '退出全屏' : '全屏'"
              @click="toggleFullscreen"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path :d="fullscreen ? 'M9 3v6H3m12-6v6h6M9 21v-6H3m12 6v-6h6' : 'M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6'" />
              </svg>
            </button>
          </div>
        </footer>
      </section>
    </template>
  </main>
</template>

<style scoped>
.progressive-classroom { display: flex; flex-direction: column; height: 100dvh; min-height: 480px; gap: 8px; padding-bottom: 8px; }
.progressive-classroom--document { height:auto; min-height:100dvh; }
.progressive-classroom:fullscreen { width: 100%; height: 100%; min-height: 0; padding: 0; background: white; }
.progressive-header { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; padding: 8px; }
.course-title { flex:1 1 10rem; min-width:0; }
.course-title .course-title-label { font-size: 18px; font-weight:600; line-height:1.4; margin: 0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.course-title p:not(.course-title-label) { margin: 2px 0 0; color: #64748b; font-size: 13px; }
.progressive-player { flex: 1; min-height: 0; display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: white; }
.progressive-classroom:fullscreen .progressive-player { border: 0; border-radius: 0; }
.cost-dialog { width:min(420px, calc(100vw - 32px)); padding:22px; border:0; border-radius:18px; color:var(--ink); line-height:1.6; }
.cost-dialog::backdrop { background:#14213d55; }
.cost-dialog h2 { font-size:19px; margin-top:0; }
.cost-dialog button { margin:4px; }
.generation-feedback { margin: 4px 16px; font-size: 14px; }
.progressive-stage { position: relative; isolation: isolate; flex: 1; min-height: 0; display: flex; }
.progressive-stage :deep(.course-classroom-player) { flex: 1; min-height: 0; height: 100%; border: 0; border-radius: 0; }
.preparing-scene { display: grid; align-content: center; justify-items: center; text-align: center; width: 100%; padding: 24px; background: white; border: 1px solid var(--line); border-radius: 10px; }
.preparing-scene h2 { font-size: 22px; }
.progressive-directory { position: absolute; z-index: 2; inset: 0 0 0 auto; width: min(320px, 100%); background: white; border: 1px solid var(--line); box-shadow: -6px 0 24px #0f172a18; overflow: auto; }
.progressive-directory h2 { padding: 16px; margin: 0; font-size: 16px; border-bottom: 1px solid var(--line); }
.progressive-directory ol { list-style: none; margin: 0; padding: 8px; }
.progressive-directory button { display: flex; flex-direction: column; gap: 3px; width: 100%; text-align: left; padding: 10px; background: white; border: 0; border-radius: 6px; color: #334155; cursor: pointer; }
.progressive-directory button[aria-current] { background: var(--accent-soft, #e0e7ff); color: var(--accent-dark, #3730a3); }
.progressive-directory small { color: #64748b; }

.generation-notice { flex-shrink: 0; max-height: 30vh; overflow: auto; padding: 8px 12px; margin: 0; background: #fff7ed; color: #9a3412; }
.progressive-navigation { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; min-height: 56px; padding: 0 12px; border-top: 1px solid var(--line); background: white; flex-shrink: 0; }
.navigation-group { display: flex; align-items: center; gap: 4px; min-width: 0; }
.navigation-center { gap: 18px; }
.navigation-end { justify-content: flex-end; }
.progressive-navigation button { display: inline-flex; justify-content: center; align-items: center; gap: 4px; height: 40px; padding: 0 8px; border: 0; border-radius: 6px; background: transparent; color: #334155; font-size: 14px; white-space: nowrap; }
.progressive-navigation button:not(:disabled):hover { background: #f1f5f9; }
.progressive-navigation button:disabled { opacity: .4; }
.progressive-navigation .toolbar-icon { width: 40px; color: #64748b; }
.progressive-navigation button[aria-pressed="true"], .progressive-navigation button[aria-expanded="true"] { color: var(--accent); }
.progressive-navigation button.play-button { width: 36px; height: 36px; padding: 0; border-radius: 50%; background: var(--accent); color: white; }
.progressive-navigation button.play-button:not(:disabled):hover { background: var(--accent-dark); }
.progressive-navigation svg { width: 18px; height: 18px; flex-shrink: 0; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.play-icon { fill: currentColor; stroke: none; }
.scene-counter { border-left: 1px solid var(--line); padding-left: 12px; font-size: 12px; color: #64748b; font-variant-numeric: tabular-nums; white-space: nowrap; }
@media (max-width: 480px) {
  .progressive-navigation { padding: 0 2px; }
  .navigation-group { gap: 2px; }
  .navigation-center { gap: 6px; }
  .page-button span { display: none; }
  .scene-counter { padding-left: 5px; }
}
</style>
