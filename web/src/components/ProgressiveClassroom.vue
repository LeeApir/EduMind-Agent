<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { FreeCourseError, readStored, writeStored, type GeneratedClassroom } from '../api/freeCourses';
import { readClassroomProgress, resumeCourseGenerationJob, savedCourseCommand, type ClassroomProgress } from '../api/courseGenerationJobs';
import { generationFailure, generationLabels, generationPhases, canContinue, continuationHint } from '../lessons/generationStatus';
import CourseClassroomPlayer from './CourseClassroomPlayer.vue';
import CourseHandout from './CourseHandout.vue';
import WorkspaceState from './WorkspaceState.vue';
import { ensureCatalogSession } from '../api/catalog';
import { coursePositions, readGeneratedPosition, saveGeneratedPosition, saveBookmark } from '../lessons/bookmark';
import { fixedClassroomJob, followSnapshot, watchSnapshotReconnect } from '../lessons/courseSnapshots';

const props = defineProps<{ reading?: boolean; initial: ClassroomProgress; owner: string }>();
const emit = defineEmits<{ home: []; view: [view: 'classroom' | 'reading'] }>();
const current = shallowRef(props.initial);
const initialJob = props.initial.job;
const positions = coursePositions(props.owner, initialJob.course_id, initialJob.job_id);
const linked = ref<string>();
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
const playback = shallowRef<{ mode: string; label: string; captions: boolean }>();
const captions = ref(true);
const autoPlay = ref(false);
const readError = ref('');
const forbidden = ref(false);
const resuming = ref(false);
const feedback = ref('');
const refreshing = ref(false);
const needsConfirmation = ref(false);
let pendingRead: Promise<void> | undefined;
let acknowledgedRevision: number | undefined;
const resumeSlot = `edumind:classroom:resume:${props.owner}:${initialJob.job_id}`;
let pendingCommand = savedCourseCommand(readStored(resumeSlot));
const abort = new AbortController();
let timer: ReturnType<typeof setTimeout> | undefined;
let stopReconnect: (() => void) | undefined;

const job = computed(() => current.value.job);
const artifact = computed(() => current.value.classroom);
const outlines = computed(() => job.value.progress?.scenes ?? []);
const ready = computed(() => artifact.value?.scenes ?? []);
const selected = computed(() => outlines.value[index.value]);
const playable = computed(() => ready.value[index.value]);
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
    if (job.value.status === 'failed') return '生成失败';
    if (job.value.status === 'running') return '生成中';
  }
  return '等待生成';
}
function selectScene(next: number, play = false) {
  if (next < 0 || next >= outlines.value.length || next === index.value) return;
  autoPlay.value = play;
  widgetFailed.value = false;
  index.value = next;
}
function openView() {
  if (!props.reading) linked.value = selected.value?.id;
  emit('view', props.reading ? 'classroom' : 'reading');
}
function sceneFinished() {
  if (selected.value) positions.saveSpeech(selected.value.id, null);
  if (props.reading) return;
  if (ready.value[index.value]?.type === 'slide') selectScene(index.value + 1, true);
}
function updatePlayback(state: NonNullable<typeof playback.value>) {
  playback.value = state;
  captions.value = state.captions;
  if (props.reading && state.mode === 'playing') player.value?.command('edumind:pause');
}
watch(() => props.reading, reading => {
  if (!reading) {
    linked.value = undefined;
    void refresh();
  }
  if (reading) {
    directory.value = false;
    player.value?.command('edumind:pause');
    if (remountOnReading.value) autoPlay.value = false;
  }
});
function navigateScene(direction: 'previous' | 'next') {
  selectScene(index.value + (direction === 'previous' ? -1 : 1));
}
function handleKeyboard(event: KeyboardEvent) {
  if (props.reading || forbidden.value || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey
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
  const cooling = job.value.status === 'failed' && job.value.resume_blocker === 'RETRY_AFTER';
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
    acceptProgress(latest);
    acknowledgedRevision = undefined;
    needsConfirmation.value = false;
    if (manual && !resuming.value) feedback.value = '已读取最新进度。';
  } catch (error) {
    if (abort.signal.aborted) return;
    needsConfirmation.value = true;
    forbidden.value = error instanceof FreeCourseError && [401, 403, 404].includes(error.status);
    readError.value = error instanceof FreeCourseError && error.code === 'CLIENT_UPGRADE_REQUIRED'
      ? '请重新打开页面以更新课堂。' : forbidden.value ? '课程不存在，或当前身份无权访问。' : '暂时无法刷新生成进度。';
  } finally {
    refreshing.value = false;
    scheduleRefresh();
  }
}
async function resume() {
  if (resuming.value || needsConfirmation.value || !canContinue(job.value)) return;
  resuming.value = true;
  feedback.value = '';
  clearTimeout(timer);
  // Recheck permission after an overlapping read before posting the saved key.
  if (pendingRead) await pendingRead;
  if (abort.signal.aborted || readError.value || !canContinue(job.value)) {
    resuming.value = false;
    feedback.value = '进度已变化或无法确认，本次没有提交。';
    scheduleRefresh();
    return;
  }
  try {
    const identity = await ensureCatalogSession();
    if (abort.signal.aborted) return;
    if (identity.owner !== props.owner) throw new FreeCourseError(403, 'IDENTITY_CHANGED');
    pendingCommand ??= { key: crypto.randomUUID(), revision: job.value.revision ?? undefined };
    writeStored(resumeSlot, pendingCommand);
    const latest = await resumeCourseGenerationJob(
      job.value.course_id, identity.csrf, pendingCommand.key, requestSignal(), pendingCommand.revision,
    );
    if (abort.signal.aborted) return;
    if (latest.job_id !== job.value.job_id) throw new FreeCourseError(502, 'INVALID_RESPONSE');
    acknowledgedRevision = latest.revision ?? undefined;
    needsConfirmation.value = true;
    feedback.value = '已提交续做，正在读取最新进度。';
    pendingCommand = undefined;
    try { sessionStorage.removeItem(resumeSlot); } catch { /* Optional browser storage. */ }
  } catch (error) {
    if (abort.signal.aborted) return;
    if (error instanceof FreeCourseError && error.code === 'COURSE_REVISION_CONFLICT') {
      pendingCommand = undefined;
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
  scheduleRefresh();
});
onBeforeUnmount(() => {
  clearTimeout(timer);
  abort.abort();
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
          <h1>{{ title }}</h1>
          <p role="status">
            {{ generationLabels[job.status] }} · 已完成 {{ ready.length }} / {{ outlines.length }} 幕
          </p>
        </div>
        <button
          class="secondary"
          type="button"
          @click="openView"
        >
          {{ reading ? '返回课堂' : '课程讲义' }}
        </button>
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
      />
      <div
        v-if="!reading && job.status === 'failed'"
        role="alert"
        class="generation-notice"
      >
        <span v-if="job.progress?.scene_order">第 {{ job.progress.scene_order }} 幕「{{ outlines[job.progress.scene_order - 1]?.title }}」停止。 </span>{{ failure }}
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
        <p v-if="!resuming && !readError && !refreshing">
          {{ continuationHint(job, ready.length) }}
        </p>
        <button
          v-if="canContinue(job) && !needsConfirmation"
          type="button"
          class="primary"
          :disabled="resuming"
          @click="resume"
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
        v-if="feedback && !reading"
        role="status"
        class="generation-feedback"
      >
        {{ feedback }}
      </p>
      <div
        v-if="readError && (reading || job.status !== 'failed')"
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
        v-show="!reading"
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
            v-else-if="displayed && (!reading || !remountOnReading)"
            ref="player"
            :key="displayed.scenes?.[0]?.id"
            :artifact="displayed"
            single-scene
            :code-execution="!reading"
            :auto-play="autoPlay && !reading"
            :resume="selected && !autoPlay ? positions.speech(selected.id) : undefined"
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
            <p>{{ selected ? stateAt(selected.order) : generationLabels[job.status] }}</p>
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
.progressive-classroom:fullscreen { width: 100%; height: 100%; min-height: 0; padding: 0; background: white; }
.progressive-header { display: flex; align-items: center; gap: 12px; padding: 8px; }
.course-title { flex: 1; min-width: 0; }
.course-title h1 { font-size: 18px; margin: 0; overflow-wrap: anywhere; }
.course-title p { margin: 2px 0 0; color: #64748b; font-size: 13px; }
.progressive-player { flex: 1; min-height: 0; display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: white; }
.progressive-classroom:fullscreen .progressive-player { border: 0; border-radius: 0; }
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
