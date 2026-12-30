<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue';
import {
  analysisLevels, assessmentCoverage, gradedByTopic, outcomes, readAnalysisAttempt,
  readAnalysisQuiz, readAnalysisTopic, roles, sources,
  type AttemptRef, type QuizRecord, type RelatedAttempt, type ReviewKind, type ReviewTarget, type TopicDetail,
} from '../api/courseAnalysis';
import { requestHandout, type Handout } from '../api/courseGenerationJobs';
import { FreeCourseError, readCourse, type GeneratedClassroom } from '../api/freeCourses';
import type { FollowupSource } from '../api/quizFollowup';
import type { QuizFeedback } from '../api/basicQuiz';

const Classroom = defineAsyncComponent(() => import('./CourseClassroomPlayer.vue'));
const HandoutReader = defineAsyncComponent(() => import('./CourseHandout.vue'));
const Practice = defineAsyncComponent(() => import('./PersonalizedPractice.vue'));
const Variant = defineAsyncComponent(() => import('./QuizFollowupVariant.vue'));

const props = defineProps<{ course: string; owner: string; version: string; topicId?: string; quizRecord?: QuizRecord; record?: AttemptRef }>();
const emit = defineEmits<{ close: []; revoked: []; recordUnavailable: [] }>();
const dialog = ref<HTMLDialogElement>();
const heading = ref<HTMLElement>();
const content = ref<HTMLElement>();
const topic = shallowRef<TopicDetail>();
const quiz = shallowRef<Awaited<ReturnType<typeof readAnalysisQuiz>>>();
const feedback = shallowRef<Awaited<ReturnType<typeof readAnalysisAttempt>>>();
const variant = shallowRef<FollowupSource>();
const material = shallowRef<{ artifact: GeneratedClassroom; chapter?: number; handout?: Handout }>();
const practice = shallowRef<{ course_id: string; course_version: string; topic_id: string }>();
const loading = ref(false);
const error = ref('');
const lifetime = new AbortController();
let backPosition: { button: HTMLElement; offset: number } | undefined;
let operation: AbortController | undefined;
let restoreFocus: HTMLElement | undefined;
const related = computed(() => topic.value?.attempts ?? quiz.value?.attempts ?? []);
const subview = computed(() => Boolean(feedback.value || material.value || practice.value));
const kinds: ReviewKind[] = ['classroom', 'handout', 'targeted_practice'];
const reviewLabels = { classroom: '回看课堂', handout: '阅读讲义', targeted_practice: '专项练习' };
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' });

async function run(work: (signal: AbortSignal) => Promise<void>, missing: string) {
  if (loading.value || lifetime.signal.aborted) return;
  loading.value = true;
  error.value = '';
  const controller = operation = new AbortController();
  const signal = AbortSignal.any([lifetime.signal, controller.signal, AbortSignal.timeout(15000)]);
  try {
    await work(signal);
  } catch (failure) {
    if (controller.signal.aborted || lifetime.signal.aborted) return;
    const status = failure instanceof FreeCourseError ? failure.status : undefined;
    if (status === 401 || status === 403) {
      emit('revoked');
      return;
    }
    if ((props.record || props.quizRecord) && (status === 404 || status === 409)) {
      emit('recordUnavailable');
    }
    error.value = status === 404 || status === 409 ? missing : '读取失败，请重试。';
  } finally {
    if (operation === controller) loading.value = false;
  }
}

function load(cursor?: string) {
  void run(async signal => {
    if (props.record) {
      const data = await readAnalysisAttempt(props.record, signal);
      signal.throwIfAborted();
      feedback.value = data;
      await loadVariant(data, props.record, signal);
    } else if (props.topicId) {
      const data = await readAnalysisTopic(props.course, props.version, props.topicId, signal, cursor);
      signal.throwIfAborted();
      topic.value = cursor && topic.value
        ? { ...data, attempts: [...topic.value.attempts, ...data.attempts] } : data;
    } else if (props.quizRecord) {
      const data = await readAnalysisQuiz(props.course, props.quizRecord, signal);
      signal.throwIfAborted();
      quiz.value = data;
    }
  }, '这条记录当前不可访问，或课程版本已更新。');
}

function openAttempt(item: RelatedAttempt, event: MouseEvent) {
  const button = event.currentTarget as HTMLElement;
  void run(async signal => {
    const data = await readAnalysisAttempt(item, signal);
    signal.throwIfAborted();
    remember(button);
    feedback.value = data;
    await loadVariant(data, item.ref, signal, button);
  }, '该题已失效或当前账号无权查看。');
}

async function loadVariant(
  data: Awaited<ReturnType<typeof readAnalysisAttempt>>, ref: AttemptRef,
  signal: AbortSignal, button?: HTMLElement,
) {
  if (!data.variantSubmission) return;
  // The summary identifies the exact paper. The variant panel still checks Q itself.
  try {
    const path = '/api/courses/' + encodeURIComponent(props.course) + '/analysis/quizzes?'
      + new URLSearchParams({ submission_id: data.variantSubmission });
    const reply = await fetch(path, { signal, cache: 'no-store', credentials: 'same-origin' });
    if (!reply.ok) throw new FreeCourseError(reply.status, 'ANALYSIS_READ_FAILED');
    const body = await reply.json();
    signal.throwIfAborted();
    const row = body.items?.[0];
    if (body.course_id === props.course && body.course_version === ref.course_version
      && body.items?.length === 1 && row?.submission_id === data.variantSubmission
      && row.course_version === ref.course_version && typeof row.paper_id === 'string'
      && row.attempts?.some((a: RelatedAttempt) => a.ref?.attempt_id === ref.attempt_id
        && a.question_id === data.item.id && a.question_version === data.item.version)) {
      variant.value = { course_id: props.course, course_version: row.course_version,
        submission_id: row.submission_id, paper_id: row.paper_id,
        question_id: data.item.id, version: data.item.version };
    }
  } catch (failure) {
    if (signal.aborted) return;
    if (failure instanceof FreeCourseError && [401, 403, 404].includes(failure.status)) {
      feedback.value = undefined;
      if (failure.status !== 404) throw failure;
      error.value = '该题已失效，无法查看原题或加练。';
      if (props.record || props.quizRecord) emit('recordUnavailable');
      else {
        await nextTick();
        button?.focus({ preventScroll: true });
      }
    } else {
      error.value = '暂时无法核对加练入口。';
    }
  }
}

function sameTarget(old: ReviewTarget, fresh?: ReviewTarget) {
  return fresh && JSON.stringify(old) === JSON.stringify(fresh);
}

function openReview(kind: ReviewKind, event: MouseEvent) {
  const target = topic.value?.links[kind];
  const button = event.currentTarget as HTMLElement;
  if (!target || !props.topicId) return;
  const topicId = props.topicId;
  void run(async signal => {
    const fresh = await readAnalysisTopic(props.course, props.version, topicId, signal);
    if (!sameTarget(target, fresh.links[kind])) throw new FreeCourseError(409, 'LOCATION_CHANGED');
    if (target.kind === 'targeted_practice') {
      signal.throwIfAborted();
      remember(button);
      practice.value = { course_id: props.course, course_version: props.version, topic_id: topicId };
      return;
    }
    const course = await readCourse(props.course, signal);
    const artifact = course.om_classroom;
    const scene = artifact?.scenes?.find(item => item.id === target.scene_id);
    const outline = artifact?.outlines?.find(item => item.id === scene?.outlineId);
    if (!artifact || !scene || !outline) throw new FreeCourseError(404, 'ANCHOR_MISSING');
    const chapter = target.kind === 'handout' ? Number(target.chapter.slice(2)) : undefined;
    const handout = chapter === undefined ? undefined : await requestHandout(props.course, signal);
    if (chapter !== undefined && (handout?.status !== 'ready'
      || !handout.draft?.core[chapter - 1]?.outlineIds.includes(outline.id))) {
      throw new FreeCourseError(404, 'ANCHOR_MISSING');
    }
    const current = await readAnalysisTopic(props.course, props.version, topicId, signal);
    signal.throwIfAborted();
    if (!sameTarget(target, current.links[kind])) throw new FreeCourseError(409, 'LOCATION_CHANGED');
    remember(button);
    material.value = chapter === undefined ? {
      artifact: { title: artifact.title, language_directive: artifact.language_directive,
        outlines: [outline], scenes: [scene] },
    } : { artifact, chapter, handout };
  }, '原版位置已失效，无法定位到对应内容。');
}

function remember(button: HTMLElement) {
  backPosition = { button, offset: content.value?.scrollTop ?? 0 };
  void nextTick(() => {
    if (content.value) content.value.scrollTop = 0;
    heading.value?.focus({ preventScroll: true });
  });
}

async function back() {
  operation?.abort();
  operation = undefined;
  loading.value = false;
  if (!subview.value || props.record) {
    emit('close');
    return;
  }
  error.value = '';
  feedback.value = variant.value = material.value = practice.value = undefined;
  await nextTick();
  const position = backPosition;
  backPosition = undefined;
  if (position && content.value) {
    content.value.scrollTop = position.offset;
    position.button.focus({ preventScroll: true });
    if (document.activeElement !== position.button) {
      requestAnimationFrame(() => {
        if (!subview.value && position.button.isConnected) position.button.focus({ preventScroll: true });
      });
    }
  }
}

function display(feedback: QuizFeedback, value: QuizFeedback['response']) {
  if (typeof value === 'string') return value;
  return value && 'options' in feedback.question
    ? feedback.question.options.filter(option => value.includes(option.id)).map(option => option.label).join('、')
    : '未作答';
}

function reason(target: TopicDetail['targets'][number]) {
  if (target.evidence_count === 0) return '暂无可核实的独立作答依据。';
  if (!target.review_suggested) return '';
  const errors = target.evidence_count - target.correct_count;
  if (errors === 1) return '首次答错，建议复习。';
  if (target.error_streak === 0) return '连续错答已达到分级判断条件，建议复习。';
  return '最近一次答错，建议复习。';
}

onMounted(() => {
  restoreFocus = document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
  dialog.value?.showModal();
  heading.value?.focus({ preventScroll: true });
  load();
});
onBeforeUnmount(() => {
  lifetime.abort();
  dialog.value?.close();
  restoreFocus?.focus({ preventScroll: true });
});
</script>

<template>
  <dialog
    ref="dialog"
    class="analysis-drawer"
    :aria-label="topic?.topic.name ?? (props.topicId ? '知识点详情' : '测验详情')"
    @cancel.prevent="back"
    @click.self="back"
  >
    <div class="drawer-frame">
      <header>
        <h2
          ref="heading"
          tabindex="-1"
        >
          {{ feedback ? '原题反馈' : practice ? '专项练习' : material ? (material.chapter ? '阅读讲义' : '回看课堂')
            : topic?.topic.name ?? (props.topicId ? '知识点详情' : '测验详情') }}
        </h2>
        <button
          type="button"
          class="secondary"
          @click="back"
        >
          {{ subview && !record ? '返回详情' : '关闭详情' }}
        </button>
      </header>
      <div
        ref="content"
        class="drawer-content"
      >
        <p
          v-if="error"
          role="alert"
        >
          {{ error }}
        </p>
        <p
          v-if="loading"
          role="status"
        >
          正在读取…
        </p>
        <div v-show="!subview">
          <section v-if="topic">
            <div class="topic-status">
              <strong>{{ analysisLevels[topic.topic.level] }}</strong>
              <span>{{ assessmentCoverage(topic.topic) }}</span>
              <span v-if="topic.topic.review_suggested">建议复习</span>
            </div>
            <h3>学习目标与判断依据</h3>
            <p v-if="gradedByTopic(topic.topic)">细分目标暂无独立作答依据。</p>
            <ul class="targets">
              <li
                v-for="target in topic.targets"
                :key="target.target_id"
              >
                <div class="target-heading">
                  <strong>{{ target.target_id }}</strong>
                  <span class="target-level">{{ analysisLevels[target.level] }}</span>
                </div>
                <p>独立作答 {{ target.evidence_count }} 道 · 答对 {{ target.correct_count }} 道</p>
                <p v-if="reason(target)">
                  {{ reason(target) }}
                </p>
              </li>
            </ul>
          </section>
          <section v-if="topic || quiz">
            <h3>{{ quiz ? '测验题目' : '相关作答' }}</h3>
            <p v-if="!related.length">
              {{ quiz?.record.detail_state === 'summary_only' ? '题目明细不可用。' : '暂无相关作答。' }}
            </p>
            <ul class="attempts">
              <li
                v-for="item in related"
                :key="item.ref.source + ':' + item.ref.attempt_id"
              >
                <div>
                  <strong>{{ sources[item.ref.source] }} · {{ item.ref.source === 'basic_quiz' ? '第 ' + item.position + ' 题 · ' : '' }}{{ outcomes[item.result] }}</strong>
                  <p>
                    {{ roles[item.role] }}<template v-if="item.role === 'counted' && !item.counted_target_ids.length">
                      · 计入知识点等级
                    </template> · {{ date.format(new Date(item.submitted_at)) }}
                  </p>
                </div>
                <button
                  type="button"
                  class="secondary"
                  :disabled="loading"
                  @click="openAttempt(item, $event)"
                >
                  查看原题
                </button>
              </li>
            </ul>
            <button
              v-if="topic?.page.next_cursor"
              type="button"
              class="secondary"
              :disabled="loading"
              @click="load(topic.page.next_cursor)"
            >
              加载更多作答
            </button>
          </section>
          <section v-if="topic">
            <h3>复习入口</h3>
            <div class="actions">
              <div
                v-for="kind in kinds"
                :key="kind"
              >
                <button
                  type="button"
                  class="secondary"
                  :disabled="loading || !topic.links[kind]"
                  @click="openReview(kind, $event)"
                >
                  {{ reviewLabels[kind] }}
                </button>
                <small v-if="!topic.links[kind]">暂无可定位的{{ kind === 'classroom' ? '课堂场景' : kind === 'handout' ? '讲义章节' : '练习入口' }}</small>
              </div>
            </div>
          </section>
          <button
            v-if="error && !topic && !quiz"
            type="button"
            class="secondary"
            :disabled="loading"
            @click="load()"
          >
            重新读取
          </button>
        </div>
        <section v-if="feedback">
          <h3>
            <span v-if="props.record">第 {{ String(feedback.position).padStart(2, '0') }} 题 · </span>{{ feedback.item.prompt }}
          </h3>
          <ul v-if="'options' in feedback.item">
            <li
              v-for="option in feedback.item.options"
              :key="option.id"
            >
              {{ option.label }}
            </li>
          </ul>
          <template v-if="feedback.saved">
            <p>{{ outcomes[feedback.saved.result] }}</p>
            <dl>
              <dt>我的作答</dt><dd>{{ display(feedback.saved, feedback.saved.response) }}</dd>
              <dt>参考答案</dt><dd>{{ display(feedback.saved, feedback.saved.reference) }}</dd>
              <dt>解析</dt><dd>{{ feedback.saved.explanation }}</dd>
            </dl>
            <Variant
              v-if="variant"
              :source="variant"
            />
          </template>
          <p v-else>
            本题未作答。
          </p>
        </section>
        <div v-if="material || practice">
          <HandoutReader
            v-if="material?.chapter && material.handout"
            :course="course"
            :owner="owner"
            :title="material.artifact.title"
            :artifact="material.artifact"
            :chapter="material.chapter"
            :verified-handout="material.handout"
          />
          <Classroom
            v-else-if="material"
            :artifact="material.artifact"
            :auto-play="false"
          />
          <Practice
            v-else-if="practice"
            :key="owner + ':' + course"
            :owner="owner"
            :initial-scope="practice"
          />
        </div>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.analysis-drawer {
  position: fixed;
  inset: 0 0 0 auto;
  margin: 0;
  width: min(100%, 630px);
  max-width: none;
  height: 100dvh;
  max-height: none;
  padding: 0;
  border: 0;
  border-inline-start: 1px solid #dce2ed;
  color: #222e46;
  overflow: hidden;
}
:global(body:has(.analysis-drawer[open])) { overflow: hidden; }
.analysis-drawer::backdrop { background: #17253a66; }
.drawer-frame { display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100%; }
header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 16px 22px; border-bottom: 1px solid #dce2ed; }
header button { flex: none; }
h2 { margin: 0; font-size: 19px; }
h3 { margin: 12px 0; }
.drawer-content { overflow: auto; overscroll-behavior: contain; padding: 12px 22px 24px; overflow-wrap: anywhere; }
section + section { margin-top:22px; padding-top:12px; border-top:1px solid var(--line,#dce2ed); }
.topic-status { display:flex; gap:6px 14px; align-items:center; flex-wrap:wrap; background:#f3f5ff; color:var(--accent); padding:10px 14px; border-radius:9px; }
.target-heading { display:flex; justify-content:space-between; align-items:baseline; gap:6px 12px; flex-wrap:wrap; }
.target-level { padding:2px 8px; border-radius:6px; color:var(--muted); background:var(--canvas); font-size:13px; }
p { margin: 4px 0; color: #536078; }
ul { list-style: none; padding: 0; margin: 0; }
.attempts li { border-top:1px solid var(--line,#dce2ed); padding:12px 0; }
.targets { display:grid; gap:8px; }
.targets li { border:1px solid var(--line,#dce2ed); border-radius:9px; padding:12px 14px; }
.attempts li { display: flex; flex-wrap: wrap; gap: 6px 14px; justify-content: space-between; align-items: center; }
.actions { display: flex; flex-wrap: wrap; gap: 12px; }
small { display: block; max-width: 12em; }
dt { font-weight: 650; }
dd { margin: 3px 0 15px; white-space: pre-wrap; }
button:focus-visible { outline: 3px solid #4674a8; outline-offset: 3px; }
</style>
