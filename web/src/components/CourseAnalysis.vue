<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import {
  analysisLevels as labels, assessmentCoverage, levels, readCourseAnalysis, readQuizHistory, type Counts, type CourseAnalysis,
  type AttemptRef, type QuizRecord,
} from '../api/courseAnalysis';
import { routeLocationKey, routerKey } from 'vue-router';
import { attemptIdMatches, type ExtensionCard } from '../api/courseRecommendations';
import { FreeCourseError } from '../api/freeCourses';
import { mistakeKinds } from '../api/mistakes';
import WorkspaceState from './WorkspaceState.vue';
import CourseAnalysisDrawer from './CourseAnalysisDrawer.vue';
import CourseReviewAdvice from './CourseReviewAdvice.vue';
import CourseExtensions from './CourseExtensions.vue';

const props = defineProps<{ course: string; owner: string }>();
const analysis = shallowRef<CourseAnalysis>();
const extensions = shallowRef<ExtensionCard[]>([]);
const route = inject(routeLocationKey, undefined);
const router = inject(routerKey, undefined);
const localTopic = ref('');
const selectedTopic = computed(() => {
  const value = route ? route.query.topic : localTopic.value;
  return typeof value === 'string' && analysis.value?.topics.some(topic => topic.topic_id === value)
    ? value : '';
});
const localAttempt = shallowRef<AttemptRef>();
const linkedAttempt = computed<AttemptRef | undefined>(() => {
  if (!route) return localAttempt.value;
  const { record_source: source, record_attempt: attempt, course_version: version } = route?.query ?? {};
  if ((source === 'basic_quiz' || source === 'variant' || source === 'personalized' || source === 'redo')
    && typeof attempt === 'string' && attemptIdMatches(source, attempt)
    && typeof version === 'string' && /^[a-f0-9]{64}$/.test(version)) {
    return { course_id: props.course, course_version: version, source, attempt_id: attempt };
  }
  return undefined;
});
const selectedQuiz = shallowRef<QuizRecord>();
const root = ref<HTMLElement>();
let openingDrawer = false;
let adviceLauncher = false;
const adviceRevision = ref(0);
let launcher: HTMLElement | undefined;

function openDrawer(event: MouseEvent, topic: string | QuizRecord) {
  if (selectedQuiz.value || selectedTopic.value || linkedAttempt.value || openingDrawer) return;
  launcher = event.currentTarget as HTMLElement;
  adviceLauncher = false;
  if (typeof topic !== 'string') {
    selectedQuiz.value = topic;
    return;
  }
  if (!router || !route) {
    localTopic.value = topic;
    return;
  }
  openingDrawer = true;
  void router.push({ query: { ...route.query, topic } }).finally(() => { openingDrawer = false; });
}

function openOriginal(ref: AttemptRef, event: MouseEvent) {
  if (selectedTopic.value || selectedQuiz.value || linkedAttempt.value || openingDrawer) return;
  if (ref.course_id !== props.course || ref.course_version !== analysis.value?.course_version) return;
  launcher = event.currentTarget as HTMLElement;
  adviceLauncher = true;
  if (!router || !route) {
    localAttempt.value = ref;
    return;
  }
  openingDrawer = true;
  void router.push({ query: { ...route.query, record_source: ref.source,
    record_attempt: ref.attempt_id, course_version: ref.course_version } }).finally(() => { openingDrawer = false; });
}

function closeDrawer() {
  if (selectedQuiz.value) {
    selectedQuiz.value = undefined;
  } else if (router && route) {
    const query = { ...route.query };
    delete query.topic;
    if (linkedAttempt.value) {
      delete query.record_source;
      delete query.record_attempt;
      delete query.course_version;
    }
    void router.replace({ query });
  } else {
    localTopic.value = '';
    localAttempt.value = undefined;
  }
}

watch([selectedTopic, selectedQuiz, linkedAttempt], async ([topic, quiz, attempt], [previousTopic, previousQuiz, previousAttempt]) => {
  if (topic || quiz || attempt || (!previousTopic && !previousQuiz && !previousAttempt)) return;
  await nextTick();
  const target = launcher?.isConnected ? launcher : previousTopic
    ? Array.from(root.value?.querySelectorAll<HTMLElement>('[data-topic]') ?? [])
      .find(el => el.dataset.topic === previousTopic) : undefined;
  target?.focus({ preventScroll: true });
  launcher = undefined;
  adviceLauncher = false;
});
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });
const records = shallowRef<QuizRecord[]>([]);
const nextCursor = ref<string | null>(null);
const issue = ref<'error' | 'forbidden' | 'invalid'>();
const historyError = ref(false);
const loadingHistory = ref(false);
const revision = ref(0);
let request: AbortController;

const bars = computed(() => {
  const distribution = analysis.value?.distribution;
  if (!distribution?.total) return [];
  return levels.map((level, index) => {
    const value = distribution[level];
    const fraction = value / distribution.total;
    return {
      level, value, label: labels[level],
      style: { '--fraction': String(fraction), '--inset': (14 + index * 13) + 'px' },
    };
  });
});

function score(row: Counts) {
  return row.accuracy === null ? '无客观作答'
    : '正确率 ' + Math.round(row.accuracy * 100) + '%（' + row.correct + '/' + row.objective_answered + '）';
}

function reset() {
  selectedQuiz.value = undefined;
  localTopic.value = '';
  localAttempt.value = undefined;
  launcher = undefined;
  adviceLauncher = false;
  analysis.value = undefined;
  extensions.value = [];
  records.value = [];
  nextCursor.value = null;
  historyError.value = false;
  loadingHistory.value = false;
  issue.value = undefined;
}

function failed(error: unknown, history: boolean) {
  const status = error instanceof FreeCourseError ? error.status : 0;
  if (status === 401 || status === 403 || status === 404) {
    reset();
    issue.value = 'forbidden';
  } else if (history) {
    historyError.value = true;
  } else {
    issue.value = status === 409 ? 'invalid' : 'error';
  }
}

function refreshInvalidAdvice() {
  if (adviceLauncher) adviceRevision.value++;
}

function revoked() {
  closeDrawer();
  request.abort();
  failed(new FreeCourseError(403, 'ANALYSIS_REVOKED'), false);
}

async function loadHistory() {
  if (!analysis.value || loadingHistory.value) return;
  const current = request;
  const cursor = nextCursor.value;
  loadingHistory.value = true;
  historyError.value = false;
  try {
    const data = await readQuizHistory(props.course, analysis.value.course_version,
      AbortSignal.any([current.signal, AbortSignal.timeout(15000)]), cursor ?? undefined);
    if (current.signal.aborted) return;
    records.value = cursor ? [...records.value, ...data.items] : data.items;
    nextCursor.value = data.page.next_cursor;
  } catch (error) {
    if (!current.signal.aborted) failed(error, true);
  } finally {
    if (!current.signal.aborted) loadingHistory.value = false;
  }
}

watch(() => [props.owner, props.course, revision.value], async (_, __, cleanup) => {
  const current = request = new AbortController();
  cleanup(() => current.abort());
  reset();
  if (!props.owner) {
    issue.value = 'forbidden';
    return;
  }
  try {
    const result = await readCourseAnalysis(props.course,
      AbortSignal.any([current.signal, AbortSignal.timeout(15000)]));
    if (current.signal.aborted) return;
    analysis.value = result;
    await loadHistory();
  } catch (error) {
    if (!current.signal.aborted) failed(error, false);
  }
}, { immediate: true });
onBeforeUnmount(() => request.abort());
</script>

<template>
  <section
    ref="root"
    class="course-analysis"
    aria-label="课程学习分析"
  >
    <header class="analysis-heading">
      <h1>课程学习分析</h1>
      <p>掌握情况与作答依据</p>
    </header>
    <WorkspaceState
      v-if="issue"
      :kind="issue"
      :heading="issue === 'forbidden' ? '无法访问本课分析' : issue === 'invalid' ? '课堂尚未完成' : '学习分析读取失败'"
      :detail="issue === 'forbidden' ? '请确认当前账号有权查看这门课程。' : '请稍后重新读取本课分析。'"
      :retry="issue !== 'forbidden'"
      @retry="revision++"
    />
    <WorkspaceState
      v-else-if="!analysis"
      kind="loading"
      detail="正在读取本课学习分析。"
    />
    <template v-else>
      <section class="surface distribution">
        <h2>知识点掌握情况</h2>
        <p
          v-if="analysis.topics_state === 'preparing'"
          role="status"
        >
          正在准备知识点清单。
        </p>
        <p v-else-if="analysis.topics_state === 'empty'">
          本课暂无可评估的知识点。
        </p>
        <div
          v-else
          class="chart"
        >
          <ul class="bars">
            <li
              v-for="bar in bars"
              :key="bar.level"
              :class="bar.level"
              :style="bar.style"
            >
              <span
                class="track"
                aria-hidden="true"
              ><span class="fill" /></span>
              <span>{{ bar.label }}</span>
              <strong>{{ bar.value }} 个</strong>
            </li>
          </ul>
          <div class="rings">
            <span
              v-for="bar in bars"
              :key="bar.level"
              :class="bar.level"
              :style="bar.style"
              class="ring"
              aria-hidden="true"
            >
              <span
                v-if="bar.value"
                class="arc"
              />
            </span>
            <span class="total">本课知识点<strong>{{ analysis.distribution?.total }}</strong></span>
          </div>
        </div>
        <p v-if="analysis.distribution?.total && analysis.distribution.unassessed === analysis.distribution.total">
          本课知识点均待评估。完成相关作答后可在这里查看掌握情况。
        </p>
      </section>
      <CourseReviewAdvice
        :key="adviceRevision"
        :course="course"
        :owner="owner"
        :version="analysis.course_version"
        :topic-ids="analysis.topics.map(topic => topic.topic_id)"
        @original="openOriginal"
        @topic="(id, event) => openDrawer(event, id)"
        @extensions="extensions = $event"
        @revoked="revoked"
      />
      <section
        v-if="analysis.topics.length"
        class="surface knowledge"
      >
        <h2>知识点明细</h2>
        <table>
          <thead>
            <tr>
              <th scope="col">知识点</th>
              <th scope="col">掌握状态</th>
              <th scope="col">已评目标</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="topic in analysis.topics"
              :key="topic.topic_id"
              :class="topic.level"
            >
              <th scope="row">{{ topic.name }}</th>
              <td>
                <span class="level">{{ labels[topic.level] }}</span>
                <span v-if="topic.review_suggested" class="review">建议复习</span>
              </td>
              <td class="coverage">{{ assessmentCoverage(topic) }}</td>
              <td>
                <button
                  type="button"
                  class="secondary"
                  :data-topic="topic.topic_id"
                  :aria-label="'查看详情 · ' + topic.name"
                  @click="openDrawer($event, topic.topic_id)"
                >
                  查看详情
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </section>
      <section class="surface results">
        <details>
          <summary><span class="analysis-disclosure" aria-hidden="true" />题型表现</summary>
          <p v-if="analysis.quiz_stats_state === 'no_submission'">
            本版还没有已提交的基础测验。
          </p>
          <p v-else-if="analysis.quiz_stats_state === 'unavailable'">
            本版测验的题目明细暂不可用。
          </p>
          <template v-else>
            <p>本版基础测验 · 正确率按已答客观题计算</p>
            <div
              v-for="row in analysis.question_types"
              :key="row.kind"
              class="result-row"
            >
              <strong>{{ mistakeKinds[row.kind] }} · {{ row.counts.issued_count }} 题</strong>
              <span>{{ score(row.counts) }}</span>
              <span>答对 {{ row.counts.correct }} · 答错 {{ row.counts.incorrect }} · 未答 {{ row.counts.blank }} · 待自评 {{ row.counts.self }}</span>
            </div>
          </template>
        </details>
        <details>
          <summary><span class="analysis-disclosure" aria-hidden="true" />测验记录</summary>
          <div
            v-for="record in records"
            :key="record.submission_id"
            class="result-row"
          >
            <strong>基础测验 · {{ record.version_state === 'current' ? '当前版' : '历史版本' }}</strong>
            <time :datetime="record.submitted_at">{{ date.format(new Date(record.submitted_at)) }}</time>
            <template v-if="record.counts">
              <span>{{ record.counts.issued_count }} 题 · 已答 {{ record.counts.answered_count }} · {{ score(record.counts) }}</span>
              <span>答对 {{ record.counts.correct }} · 答错 {{ record.counts.incorrect }} · 未答 {{ record.counts.blank }} · 待自评 {{ record.counts.self }}</span>
            </template>
            <span v-else>仅保留交卷记录，题目明细不可用。</span>
            <button
              v-if="record.counts"
              type="button"
              class="secondary"
              @click="openDrawer($event, record)"
            >
              查看测验详情
            </button>
          </div>
          <p
            v-if="loadingHistory"
            role="status"
          >
            正在读取测验记录。
          </p>
          <p
            v-else-if="historyError"
            role="alert"
          >
            测验记录读取失败。
          </p>
          <p v-else-if="!records.length">
            暂无测验记录。
          </p>
          <button
            v-if="historyError || nextCursor"
            type="button"
            class="secondary"
            :disabled="loadingHistory"
            @click="loadHistory"
          >
            {{ historyError ? '重新读取测验记录' : '加载更多' }}
          </button>
        </details>
      </section>
      <CourseExtensions
        :owner="owner"
        :course="course"
        :version="analysis.course_version"
        :cards="extensions"
        @invalidated="revision++"
      />
      <CourseAnalysisDrawer
        v-if="selectedTopic || selectedQuiz || linkedAttempt"
        :key="owner + ':' + course + ':' + analysis.course_version + ':' + (linkedAttempt?.attempt_id || selectedTopic || selectedQuiz?.submission_id)"
        :owner="owner"
        :course="course"
        :version="analysis.course_version"
        :topic-id="selectedTopic || undefined"
        :quiz-record="selectedQuiz"
        :record="linkedAttempt"
        @close="closeDrawer"
        @revoked="revoked"
        @record-unavailable="refreshInvalidAdvice"
      />
    </template>
  </section>
</template>

<style scoped>
.course-analysis {
  display: grid;
  gap: 18px;
  min-width: 0;
  width:min(100%,1240px);
  margin:0 auto;
  padding:clamp(16px, 3vw, 36px) clamp(16px, 3vw, 40px) 48px;
  color: var(--ink, #222e46);
  container-type: inline-size;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}
.analysis-heading { margin-bottom:4px; }
.analysis-heading h1 { margin:0; font:750 clamp(26px,3vw,34px)/1.35 system-ui,sans-serif; }
.analysis-heading p { margin:4px 0 0; }
.course-analysis > :deep(.workspace-state) { margin:0; }
.surface { padding: clamp(16px, 3cqw, 28px); min-width: 0; }
h2 { margin: 0 0 16px; font-size: 18px; }
p { margin: 8px 0; color: var(--muted, #536078); }
ul { list-style: none; margin: 0; padding: 0; }
.proficient { --tone: #328365; --tint: #e2f2eb; }
.basic { --tone: #4674a8; --tint: #e8eff9; }
.initial { --tone: #a26a24; --tint: #f8eedc; }
.not_mastered { --tone: #b5534a; --tint: #f9e9e6; }
.unassessed { --tone: #69768e; --tint: #edf0f5; }
.chart { display: grid; grid-template-columns: minmax(0, 2fr) minmax(180px, 1fr); align-items: center; gap: clamp(16px,4cqw,36px); }
.bars { display: grid; gap: 14px; font-size: 14px; }
.bars li { display: grid; grid-template-columns: minmax(0, 1fr) 5em 3em; gap: 12px; align-items: center; }
.bars strong { text-align: right; white-space: nowrap; }
.track, .fill { display: block; height: 9px; border-radius: 9px; }
.track { background: #edf0f5; }
.fill { background: var(--tone); width: calc(var(--fraction) * 100%); }
.rings { position: relative; width: min(100%, 224px); aspect-ratio:1; display: grid; place-items: center; justify-self: center; }
.ring { position: absolute; inset: var(--inset); border-radius: 50%; border: 8px solid var(--tint); }
.arc {
  position: absolute;
  inset: -8px;
  border-radius: 50%;
  background: conic-gradient(var(--tone) calc(var(--fraction) * 1turn), transparent 0);
  mask: radial-gradient(closest-side, transparent calc(100% - 8px), #000 calc(100% - 8px));
}
.arc::before, .arc::after {
  content: '';
  position: absolute;
  inset: 0;
  background: radial-gradient(circle at 50% 4px, var(--tone) 4px, transparent 4px);
}
.arc::after { transform: rotate(calc(var(--fraction) * 1turn)); }
.total { display: grid; text-align: center; font-size: 13px; color: var(--muted, #536078); }
.total strong { font-size: 26px; line-height: 1.25; color: var(--ink, #222e46); }
.result-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 20px;
  padding-block: 14px;
  border-top: 1px solid var(--line, #dce2ed);
}
@container (min-width: 621px) {
  .result-row { display: grid; grid-template-columns: 10em 11em minmax(0, 1fr); }
  .result-row:has(time) { grid-template-columns: 11em 12em minmax(0, 1fr); }
  .result-row:has(time) span:last-child { grid-column: 3; }
}
.knowledge table { width:100%; border-collapse:collapse; text-align:left; font-size:14px; }
.knowledge thead { color:var(--muted); background:var(--canvas); }
.knowledge th,.knowledge td { padding:10px 12px; border-bottom:1px solid var(--line); }
.knowledge tbody tr:last-child > * { border-bottom:0; }
.knowledge tr > :last-child { text-align:right; }
.level { display:inline-block; color: var(--tone); background: var(--tint); padding: 2px 10px; border-radius: 16px; font-weight: 600; }
.coverage { min-width: 5em; }
.review { display:block; margin-top:3px; font-size:12px; color: var(--warning, #81531c); }
.results { padding-block: 4px; }
details + details { border-top: 1px solid var(--line, #dce2ed); }
summary { display:flex; align-items:center; gap:10px; list-style:none; cursor:pointer; padding-block:14px; font-weight:650; }
summary::-webkit-details-marker { display:none; }
.analysis-disclosure { display:grid; place-items:center; width:24px; height:24px; border-radius:6px; color:var(--accent); }
.analysis-disclosure::before { content:''; width:11px; height:13px; background:currentColor; clip-path:polygon(12% 2%,94% 50%,12% 98%); }
details[open] > summary .analysis-disclosure::before { transform:rotate(90deg); }
summary:is(:hover,:focus-visible) .analysis-disclosure { background:var(--accent-soft); }
summary:focus-visible, button:focus-visible { outline: 3px solid #4674a8; outline-offset: 3px; }
.result-row { font-size: 14px; }
.result-row span, time { color: var(--muted, #536078); }
button { margin-block: 12px; }
.knowledge button, .result-row button { margin-block: 0; }
@container (max-width: 620px) {
  .chart { grid-template-columns: 1fr; gap: 10px; }
  .bars li { gap: 8px; }
  .knowledge th,.knowledge td { padding:8px 4px; }
  .knowledge .level { padding:2px 5px; }
  .knowledge button { padding:5px 6px; line-height:1.3; }
  .coverage { min-width:0; }
  .result-row { align-items: start; flex-direction: column; }
}
</style>
