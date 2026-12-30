<script setup lang="ts">
import { automaticHint, pendingHint } from '../lessons/generationStatus';
import { computed, nextTick, watch, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue';
import { requestHandout, savedCourseCommand, type Handout } from '../api/courseGenerationJobs';
import { readSession } from '../api/auth';
import { ensureCatalogSession } from '../api/catalog';
import AccountContinuation from './AccountContinuation.vue';
import CourseClassroomPlayer from './CourseClassroomPlayer.vue';
import type { coursePositions } from '../lessons/bookmark';
import type { MaterialCue } from '../lessons/analysisNavigation';
import { useLearningPosition } from '../lessons/learningPosition';
import { caseFor } from '../lessons/handoutCases';
import { fixedHandout, followSnapshot, watchSnapshotReconnect } from '../lessons/courseSnapshots';
import { FreeCourseError, readStored, writeStored, type GeneratedClassroom } from '../api/freeCourses';

const failureMessages: Record<string, string> = {
  BUDGET: '本次未能完成讲义。',
  PROVIDER_CAPABILITY_UNAVAILABLE: '当前没有可用的模型配置。',
  RESULT_MISSING: '讲义生成已返回，但结果未能保存。',
  TAKEOVER_LIMIT: '讲义多次中断，已暂停生成。',
  RETRY_AFTER: '请稍后再重试讲义。',
  JSON_PARSE: '没有识别出可读取的讲义。',
  JSON_REPAIR: '讲义格式有误，无法自动修复。',
  DRAFT_STRUCTURE: '讲义内容缺失或格式不符合要求。',
  CORE_MAPPING: '讲义知识点与本课大纲不匹配。',
  CASE_MAPPING: '讲义案例与课堂演示没有正确对应。',
  OUTPUT_TRUNCATED: '讲义还没写完，生成就中断了。',
  INVALID_DRAFT: '这份讲义未通过检查。',
  TRIAL_AUTHORIZATION_UNAVAILABLE: '当前没有生成权限。',
};

const props = defineProps<{ course: string; owner: string; title: string; artifact?: GeneratedClassroom | null; status?: string; verifiedHandout?: Handout; linked?: string; chapter?: number; targetCue?: MaterialCue; positions?: ReturnType<typeof coursePositions> }>();
const response = shallowRef<Handout>();
const canRetry = computed(() => !pendingBinding.value && !response.value?.auto_recovering && response.value?.status === 'failed'
  && response.value.error !== 'UNKNOWN_RESULT' && response.value.retry_available === true
  && !response.value.retry_blocker);
const canBind = computed(() => !pendingCommand && !pendingBinding.value && response.value?.scheduler_version === 2
  && response.value.policy === 'step' && response.value.status === 'failed' && !response.value.auto_recovering
  && response.value.error !== 'UNKNOWN_RESULT' && response.value.retry_available === false
  && response.value.retry_blocker === 'TRIAL_AUTHORIZATION_UNAVAILABLE');
const draft = computed(() => response.value?.draft);
const examples = computed(() => draft.value?.cases.map(item => ({
  ...item, evidence: caseFor(props.course, props.artifact, item.outlineId),
})));
const busy = ref(false);
const problem = ref('');
const abort = new AbortController();
let timer: ReturnType<typeof setTimeout>;
let stopReconnect: (() => void) | undefined;
let inaccessible = false;
let acknowledgedRevision: number | undefined;
const slot = 'edumind:handout:retry:' + props.owner + ':' + props.course;
let pendingCommand = savedCourseCommand(readStored(slot));
const pendingBinding = ref(Boolean(pendingCommand?.permission));
const chapters = computed(() => ['一、核心知识', '二、详细案例', '三、小结与思考',
  ...(draft.value?.reading.length ? ['拓展阅读'] : [])]);
const active = ref(0);
const paper = ref<HTMLElement>();
const readingPosition = useLearningPosition(() => props.owner && draft.value
  ? { owner: props.owner, course: props.course } : undefined, 'handout');
let movedByUser = false;
let manualUntil = 0;
let lastAnchor = 'title';
let scrollStart = lastAnchor;
let settleScroll: ReturnType<typeof setTimeout> | undefined;

function markScroll() {
  movedByUser = true;
  const now = performance.now();
  if (manualUntil <= now) scrollStart = lastAnchor;
  manualUntil = now + 600;
}

function scrollbar(event: PointerEvent) {
  const el = paper.value;
  if (el && event.target === el
    && event.clientX >= el.getBoundingClientRect().left + el.clientLeft + el.clientWidth) markScroll();
}

function scrollKey(event: KeyboardEvent) {
  if (event.target === paper.value && ['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) markScroll();
}
const preview = shallowRef<GeneratedClassroom>();
const dialog = ref<HTMLDialogElement>();
async function demonstrate(order: number) {
  const artifact = props.artifact;
  const scene = artifact?.scenes?.[order - 1];
  const outline = artifact?.outlines?.[order - 1];
  if (!artifact || !scene || !outline || scene.stageId !== props.course) return;
  preview.value = { title: artifact.title, language_directive: artifact.language_directive, outlines: [outline], scenes: [scene] };
  await nextTick();
  dialog.value?.showModal();
}
const missingAnchor = ref(false);
watch([draft, () => props.targetCue], async ([value, cue], old) => {
  if (!value) return;
  await nextTick();
  const el = paper.value;
  if (!el) return;
  const index = props.chapter ? props.chapter - 1
    : value.core.findIndex(section => props.linked && section.outlineIds.includes(props.linked));
  const saved = props.positions?.reading();
  const exact = cue?.locator.kind === 'handout' ? cue.locator : undefined;
  const latest = readingPosition.latest();
  const remote = !exact && index < 0 && !saved ? await latest : undefined;
  if ((movedByUser && cue === old[1]) || draft.value !== value || props.targetCue !== cue || paper.value !== el) return;
  const anchor = exact?.anchor ?? (index >= 0 ? 'topic-' + index : saved?.anchor ?? (remote?.kind === 'handout' ? remote.anchor : undefined));
  const target = [...el.querySelectorAll<HTMLElement>('[data-anchor]')].find(node => node.dataset.anchor === anchor);
  missingAnchor.value = Boolean(exact && !target);
  if (target) {
    if (exact) {
      manualUntil = 0;
      clearTimeout(settleScroll);
      target.tabIndex = -1;
      target.focus({ preventScroll: true });
    }
    lastAnchor = target.dataset.anchor ?? 'title';
    el.scrollTop += target.getBoundingClientRect().top - el.getBoundingClientRect().top
      + (exact ? (exact.offset ?? -24) : index >= 0 ? -24 : saved?.offset ?? 0);
  }
});
function jump(index: number) {
  const heading = paper.value?.querySelectorAll<HTMLElement>('h2')[index];
  movedByUser = true;
  manualUntil = 0;
  clearTimeout(settleScroll);
  if (heading?.dataset.anchor) {
    lastAnchor = heading.dataset.anchor;
    readingPosition.record({ action: 'chapter_selected', locator: { kind: 'handout', anchor: lastAnchor } });
  }
  heading?.focus({ preventScroll: true });
  const el = paper.value;
  if (heading && el) el.scrollTop += heading.getBoundingClientRect().top - el.getBoundingClientRect().top - 24;
  active.value = index;
}
function track() {
  const el = paper.value;
  if (!el) return;
  const top = el.getBoundingClientRect().top;
  const anchor = [...el.querySelectorAll<HTMLElement>('[data-anchor]')].reverse()
    .find(node => node.getBoundingClientRect().top <= top + 48);
  const anchorId = anchor?.dataset.anchor;
  if (anchor && anchorId) {
    props.positions?.saveReading(anchorId, top - anchor.getBoundingClientRect().top);
    if (manualUntil > performance.now() && anchorId !== lastAnchor) {
      clearTimeout(settleScroll);
      settleScroll = setTimeout(() => {
        if (lastAnchor !== scrollStart) {
          readingPosition.record({ action: 'read_anchor', locator: { kind: 'handout', anchor: lastAnchor } });
          scrollStart = lastAnchor;
        }
      }, 150);
    }
    lastAnchor = anchorId;
  }
  el.querySelectorAll('h2').forEach((h, i) => {
    if (h.getBoundingClientRect().top <= top + 65) active.value = i;
  });
}
async function load(retry = false, permission?: string) {
  if ((retry && !(permission ? canBind.value : canRetry.value)) || busy.value || inaccessible || abort.signal.aborted) return;
  clearTimeout(timer);
  busy.value = true;
  problem.value = '';
  try {
    let command;
    if (retry) {
      const identity = await (permission ? readSession(abort.signal) : ensureCatalogSession());
      if (identity.owner !== props.owner || abort.signal.aborted || (permission && 'guest' in identity && identity.guest))
        throw new FreeCourseError(403, 'IDENTITY_CHANGED');
      if (permission && pendingCommand) return;
      if (permission) {
        const latest = await requestHandout(props.course, abort.signal);
        if (abort.signal.aborted) return;
        const revision = response.value?.revision;
        response.value = latest;
        if (latest.scheduler_version !== 2 || revision !== latest.revision || !canBind.value) {
          problem.value = '讲义进度已变化，本次未提交重试。';
          return;
        }
      }
      pendingCommand ??= { key: crypto.randomUUID(), revision: response.value?.revision ?? undefined, permission };
      pendingBinding.value = Boolean(permission);
      writeStored(slot, pendingCommand);
      command = { csrf: identity.csrf, ...pendingCommand };
    }
    const read = () => requestHandout(props.course,
      AbortSignal.any([abort.signal, AbortSignal.timeout(15000)]));
    if (command) {
      const accepted = await requestHandout(props.course,
        AbortSignal.any([abort.signal, AbortSignal.timeout(15000)]), command);
      if (abort.signal.aborted) return;
      acknowledgedRevision = accepted.revision ?? undefined;
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(slot, null);
    }
    const latest = await followSnapshot(response.value, read, value => value, fixedHandout);
    if (abort.signal.aborted) return;
    if (!latest || (acknowledgedRevision !== undefined
      && (latest.revision ?? -1) < acknowledgedRevision)) {
      throw new FreeCourseError(502, 'STALE_RESPONSE');
    }
    acknowledgedRevision = undefined;
    response.value = latest;
    if (retry || latest.status !== 'failed' || (pendingCommand && pendingCommand.revision !== (latest.revision ?? undefined))) {
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(slot, null);
    }
  } catch (error) {
    if (abort.signal.aborted) return;
    if (error instanceof FreeCourseError && [401, 403, 404].includes(error.status)) {
      inaccessible = true;
      response.value = undefined;
    }
    if (error instanceof FreeCourseError && (error.code === 'COURSE_REVISION_CONFLICT' || (permission && error.status === 409))) {
      pendingCommand = undefined;
      pendingBinding.value = false;
      writeStored(slot, null);
    }
    problem.value = error instanceof FreeCourseError && error.code === 'CLIENT_UPGRADE_REQUIRED'
      ? '请重新打开页面以更新讲义。' : retry ? '未能确认讲义重试结果，请重新读取讲义。' : '无法读取讲义，请检查连接或登录身份。';
  } finally {
    busy.value = false;
    if (!abort.signal.aborted && !inaccessible) {
      const cooling = response.value?.retry_blocker === 'RETRY_AFTER';
      const active = ['waiting', 'queued', 'running'].includes(response.value?.status ?? '');
      if (cooling || active || problem.value) {
        timer = setTimeout(() => load(), cooling ? 10000 : problem.value ? 3000 : 1200);
      }
    }
  }
}
onMounted(() => {
  if (props.verifiedHandout) {
    response.value = props.verifiedHandout;
    return;
  }
  stopReconnect = watchSnapshotReconnect(() => { void load(); });
  void load();
});
onBeforeUnmount(() => {
  clearTimeout(timer);
  clearTimeout(settleScroll);
  abort.abort();
  stopReconnect?.();
});
</script>

<template>
  <section
    v-if="draft"
    class="handout"
    aria-label="课程讲义"
  >
    <nav aria-label="讲义目录">
      <strong>讲义目录</strong>
      <button
        v-for="(label, i) in chapters"
        :key="label"
        type="button"
        :aria-current="active === i ? 'location' : undefined"
        @click="jump(i)"
      >
        {{ label }}
      </button>
    </nav>
    <article
      ref="paper"
      tabindex="0"
      @scroll="track"
      @wheel.passive="markScroll"
      @touchmove.passive="markScroll"
      @pointerdown.passive="scrollbar"
      @keydown="scrollKey"
    >
      <p
        v-if="missingAnchor"
        role="status"
      >
        原位置不可用，已打开课程讲义。
      </p>
      <div class="measure">
        <small>课程讲义 · AI 草稿</small>
        <h1 data-anchor="title">
          {{ title }}
        </h1>
        <h2
          data-anchor="core"
          tabindex="-1"
        >
          {{ chapters[0] }}
        </h2>
        <section
          v-for="(item, i) in draft.core"
          :key="i"
          :data-anchor="'topic-' + i"
        >
          <h3><span>1.{{ i + 1 }}</span> {{ item.title }}</h3>
          <p
            v-for="(paragraph, j) in item.paragraphs"
            :key="j"
          >
            {{ paragraph }}
          </p>
        </section>
        <h2
          data-anchor="cases"
          tabindex="-1"
        >
          {{ chapters[1] }}
        </h2>
        <p v-if="!draft.cases.length">
          本课暂无可核对的独立案例。
        </p>
        <section
          v-for="(item, i) in examples"
          :key="item.outlineId"
          :data-anchor="'case-' + item.outlineId"
        >
          <h3><span>2.{{ i + 1 }}</span> {{ item.question }}</h3>
          <template v-if="item.evidence">
            <button
              type="button"
              class="secondary"
              @click="demonstrate(item.evidence.order)"
            >
              查看第 {{ item.evidence.order }} 幕 · {{ item.evidence.title }} ↗
            </button>
            <p v-if="!item.evidence.blocks.length">
              本幕缺少可核对的材料。
            </p>
            <template
              v-for="(block, j) in item.evidence.blocks"
              :key="j"
            >
              <pre
                v-if="block.code"
                :data-source="block.source"
              ><code>{{ block.text }}</code></pre>
              <p
                v-else
                :data-source="block.source"
              >
                {{ block.text }}
              </p>
            </template>
          </template>
          <p v-else-if="status === 'failed'">
            本例对应的课堂内容尚未完成，可先阅读其他章节。
          </p>
          <p v-else-if="status === 'succeeded'">
            本幕缺少可核对的材料。
          </p>
          <p v-else>
            正在准备课堂材料，可先阅读其他章节。
          </p>
        </section>
        <h2
          data-anchor="summary"
          tabindex="-1"
        >
          {{ chapters[2] }}
        </h2>
        <h3><span>3.1</span> 本节小结</h3>
        <p>{{ draft.summary }}</p>
        <h3><span>3.2</span> 思考题</h3>
        <blockquote>{{ draft.reflection.question }}</blockquote>
        <details>
          <summary>思考提示</summary>
          <p>{{ draft.reflection.hint }}</p>
        </details>
        <details>
          <summary>参考分析</summary>
          <p>{{ draft.reflection.analysis }}</p>
        </details>
        <template v-if="draft.reading.length">
          <h2
            data-anchor="reading"
            tabindex="-1"
          >
            拓展阅读
          </h2>
          <section
            v-for="source in draft.reading"
            :key="source.location"
          >
            <h3>{{ source.title }}</h3>
            <p>{{ source.extension }}</p>
            <small>{{ source.location }}</small>
          </section>
        </template>
      </div>
    </article>
    <dialog
      ref="dialog"
      aria-label="课堂案例"
      @close="preview = undefined"
    >
      <button
        type="button"
        class="secondary"
        autofocus
        @click="dialog?.close()"
      >
        返回讲义
      </button>
      <CourseClassroomPlayer
        v-if="preview"
        :artifact="preview"
      />
    </dialog>
  </section>
  <section
    v-else
    class="pending"
    role="status"
  >
    <template v-if="busy && response?.status === 'failed' && pendingCommand">
      正在确认讲义重试…
    </template>
    <template v-else-if="problem">
      {{ problem }}
      <button
        class="secondary"
        @click="load()"
      >
        重新读取
      </button>
    </template>
    <template v-else-if="busy && !response">
      正在读取讲义…
    </template>
    <template v-else-if="response?.status === 'failed' && response.error === 'UNKNOWN_RESULT'">
      {{ pendingHint }}课堂进度已保留。
      <button
        type="button"
        class="secondary"
        :disabled="busy"
        @click="load()"
      >
        {{ busy ? '正在读取讲义…' : '重新读取讲义' }}
      </button>
    </template>
    <template v-else-if="response?.status === 'failed'">
      {{ failureMessages[response.error ?? ''] ?? '讲义生成失败。' }}课堂进度已保留。
      <template v-if="pendingBinding">上次重试结果待核实，请重新读取讲义。
        <button type="button" class="secondary" :disabled="busy" @click="load()">重新读取讲义</button>
      </template>
      <template v-else-if="canRetry">
        可以继续，重试只生成讲义。
        <button
          class="secondary"
          :disabled="busy"
          @click="load(true)"
        >
          {{ busy ? '正在重试讲义…' : '重试讲义' }}
        </button>
      </template>
      <template v-else-if="canBind">
        请确认当前模型的讲义授权。
        <AccountContinuation
          :key="response.revision ?? undefined"
          :owner="owner"
          purpose="handout"
          :disabled="busy"
          :submit="permission => load(true, permission)"
        />
      </template>
      <template v-else>
        {{ response.retry_blocker && response.retry_blocker !== response.error ? failureMessages[response.retry_blocker] ?? '' : '' }}当前无法重试讲义。{{ artifact?.scenes?.length ? '可返回课堂学习已完成的内容。' : '请返回课堂查看进度。' }}
      </template>
    </template>
    <template v-else-if="response?.status === 'unavailable'">
      本课暂无讲义。
    </template>
    <template v-else>
      正在准备讲义。<span v-if="response?.auto_recovering === true && ['queued', 'running'].includes(response.status)">{{ automaticHint }}</span>{{ artifact?.scenes?.length ? '你可以先回课堂学习。' : '' }}
    </template>
  </section>
</template>

<style scoped>
.handout { display: grid; grid-template-columns: 215px minmax(0,1fr); flex: 1; min-height: 0; background: white; border-top: 1px solid var(--line); color: #203149; }
dialog { width: min(94vw,1100px); border: 0; border-radius: 12px; padding: 12px; }
dialog::backdrop { background: #14223abd; }
dialog :deep(iframe) { width: 100%; height: 72dvh; margin-top: 8px; }
.pending { margin: auto; padding: 32px; display: grid; gap: 16px; justify-items: center; }
nav { padding: 32px 14px; background: #f6f8fc; border-right: 1px solid var(--line); overflow: auto; }
nav strong { display: block; margin: 0 14px 18px; color: #576882; font-size: 13px; }
nav button { display: block; width: 100%; padding: 13px; border: 0; border-left: 3px solid transparent; text-align: left; color: inherit; background: transparent; cursor: pointer; }
nav button:hover, nav button[aria-current] { color: var(--accent-dark); background: var(--accent-soft); border-color: var(--accent); }
article { overflow: auto; overscroll-behavior: contain; overflow-wrap: anywhere; }
.measure { max-width: 49rem; padding: 42px clamp(20px,4vw,56px) 45vh; margin: auto; }
small { color: #576882; font-size: 13px; }
h1,h2 { font-family: "Songti SC","Noto Serif CJK SC",serif; letter-spacing: .02em; }
h1 { font-size: clamp(26px,3vw,34px); margin: 12px 0 32px; }
h2 { margin: 42px 0 16px; padding-bottom: 12px; border-bottom: 1px solid var(--line); font-size: 24px; scroll-margin-top: 24px; }
h3 { font-size: 18px; margin: 26px 0 12px; }
h3 span { color: var(--accent); font: 600 15px ui-monospace,monospace; margin-right: 6px; }
p,blockquote { font-size: 16px; line-height: 1.95; margin: 12px 0; white-space: pre-wrap; }
pre { overflow: auto; background: #14223a; color: #eff6ff; padding: 18px; border-radius: 8px; line-height: 1.65; }
blockquote { border-left: 3px solid var(--accent); background: #f6f8fc; padding: 16px 20px; }
details { border-bottom: 1px solid var(--line); padding: 14px 0; }
summary { cursor: pointer; color: var(--accent-dark); font-weight: 600; }
@media (max-width: 760px) {
  .handout { grid-template-columns: minmax(0,1fr); grid-template-rows: auto minmax(0,1fr); }
  nav { display: flex; padding: 0; }
  nav strong { display: none; }
  nav button { flex: 1 0 auto; width: auto; white-space: nowrap; padding: 12px 8px; border-left: 0; border-bottom: 2px solid transparent; font-size: 13px; }
  .measure { padding-top: 22px; }
}
</style>
