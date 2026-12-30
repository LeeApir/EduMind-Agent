<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import { type AttemptRef, type QuizRecord, outcomes, sources } from '../api/courseAnalysis';
import { FreeCourseError } from '../api/freeCourses';
import { readLearningOverview, type OverviewCourse } from '../api/learningOverview';
import {
  abilities, behaviors, readLearningProfile, readProfileBehavior,
  type Behavior, type BehaviorPage, type LearningProfile, type ProfileAttempt,
} from '../api/learningProfile';
import CourseAnalysisDrawer from './CourseAnalysisDrawer.vue';
import LearningEvaluation from './LearningEvaluation.vue';
import LearningProfileRadar from './LearningProfileRadar.vue';
import WorkspaceState from './WorkspaceState.vue';

const props = withDefaults(defineProps<{ owner: string; active?: boolean; timeZone?: string; filterTarget?: HTMLElement }>(), {
  active: true, timeZone: '',
});
const zone = computed(() => props.timeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC');
const date = computed(() => new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short', timeStyle: 'short', timeZone: zone.value,
}));
const options = shallowRef<OverviewCourse[]>();
const course = ref('');
const selected = computed(() => options.value?.find(entry => entry.course_id === course.value));
const data = shallowRef<LearningProfile>();
const issue = ref<'forbidden' | 'error'>();
const refresh = ref(0);
const details = ref(false);
const behavior = ref<Behavior>();
const behaviorPage = shallowRef<BehaviorPage>();
const behaviorError = ref(false);
const behaviorLoading = ref(false);
const drawer = shallowRef<{ record?: AttemptRef; quizRecord?: QuizRecord }>();
let behaviorRequest: AbortController | undefined;

function signal(controller: AbortController) {
  return AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
}
function denied(error: unknown) {
  return error instanceof FreeCourseError && [401, 403].includes(error.status);
}
function resetDetails() {
  details.value = false;
  drawer.value = undefined;
  behaviorRequest?.abort();
  behavior.value = undefined;
  behaviorPage.value = undefined;
  behaviorLoading.value = behaviorError.value = false;
}
function forbidden() {
  resetDetails();
  data.value = options.value = undefined;
  issue.value = 'forbidden';
}
function profileError(error: unknown) {
  if (denied(error)) forbidden();
  else {
    if (error instanceof FreeCourseError && error.status === 404) {
      options.value = options.value?.filter(entry => entry.course_id !== course.value);
      course.value = '';
    }
    issue.value = 'error';
  }
}

watch(() => [props.owner, props.active, zone.value, refresh.value] as const, async (current, old, cleanup) => {
  const controller = new AbortController();
  cleanup(() => controller.abort());
  if (current[0] !== old?.[0]) course.value = '';
  options.value = undefined;
  data.value = undefined;
  issue.value = undefined;
  resetDetails();
  if (!props.active) return;
  if (!props.owner) {
    forbidden();
    return;
  }
  try {
    const overview = await readLearningOverview('7', zone.value, signal(controller));
    if (controller.signal.aborted) return;
    const visible = overview.courses.filter(entry => entry.action === 'analysis');
    if (!visible.some(entry => entry.course_id === course.value)) course.value = visible[0]?.course_id ?? '';
    options.value = visible;
  } catch (error) {
    if (!controller.signal.aborted) profileError(error);
  }
}, { immediate: true, flush: 'sync' });

watch(selected, async (entry, _, cleanup) => {
  const controller = new AbortController();
  cleanup(() => controller.abort());
  data.value = undefined;
  resetDetails();
  if (!entry) return;
  issue.value = undefined;
  try {
    const profile = await readLearningProfile(entry.course_id, entry.course_version, signal(controller));
    if (!controller.signal.aborted) data.value = profile;
  } catch (error) {
    if (!controller.signal.aborted) profileError(error);
  }
}, { flush: 'sync' });
onBeforeUnmount(() => behaviorRequest?.abort());

async function showBehavior(kind: Behavior, more = false) {
  const profile = data.value;
  if (!profile) return;
  behaviorRequest?.abort();
  const controller = behaviorRequest = new AbortController();
  if (!more && behavior.value === kind) {
    behavior.value = behaviorPage.value = undefined;
    behaviorLoading.value = behaviorError.value = false;
    return;
  }
  const previous = more ? behaviorPage.value : undefined;
  behavior.value = kind;
  behaviorLoading.value = true;
  behaviorPage.value = previous;
  behaviorError.value = false;
  try {
    const page = await readProfileBehavior(profile, kind, signal(controller), previous?.next_cursor ?? undefined);
    if (!controller.signal.aborted) {
      behaviorPage.value = { ...page, items: [...(previous?.items ?? []), ...page.items] };
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      if (denied(error)) forbidden();
      else if (error instanceof FreeCourseError && [404, 409].includes(error.status)) refresh.value++;
      else behaviorError.value = true;
    }
  } finally {
    if (!controller.signal.aborted) behaviorLoading.value = false;
  }
}

function attemptLabel(item: ProfileAttempt) {
  return [sources[item.ref.source], item.ref.source === 'basic_quiz' ? '第 ' + item.position + ' 题' : '',
    item.result ? outcomes[item.result] : '有分项作答', date.value.format(new Date(item.submitted_at))]
    .filter(Boolean).join(' · ');
}
const assessed = computed(() => data.value?.dimensions.filter(axis => axis.plot_value !== null).length ?? 0);
const quizCounts = computed(() => data.value?.quiz?.counts);
</script>

<template>
  <section
    class="learning-profile"
    aria-label="学习画像"
  >
    <Teleport :to="filterTarget" :disabled="!filterTarget">
      <label
        v-if="active && options?.length"
        class="profile-picker"
      >
        <span>课程</span>
        <select v-model="course">
          <option
            v-if="!course"
            disabled
            value=""
          >选择课程</option>
          <option
            v-for="entry in options"
            :key="entry.course_id"
            :value="entry.course_id"
          >{{ entry.title }}</option>
        </select>
      </label>
    </Teleport>
    <WorkspaceState
      v-if="issue"
      :kind="issue"
      :heading="issue === 'forbidden' ? '无法访问学习画像' : '学习画像读取失败'"
      :detail="issue === 'forbidden' ? '请登录正式账号查看个人学习画像。' : '请重新读取课程与作答记录。'"
      :retry="issue === 'error'"
      @retry="refresh++"
    />
    <WorkspaceState
      v-else-if="options && !options.length"
      kind="empty"
      heading="暂无可查看的课程"
      detail="完成本人课程后即可查看学习画像。"
    />
    <WorkspaceState
      v-else-if="!data"
      kind="loading"
      detail="正在读取学习画像。"
    />
    <div
      v-else-if="data.state === 'before_first_quiz'"
      class="profile-surface"
    >
      <h2>能力表现 · 待评估</h2>
      <p>完成基础测验后，这里会显示你的作答表现和分析依据。</p>
      <p v-if="data.practice_entry === 'my_learning'">
        这门课暂无可用的基础测验。
      </p>
      <RouterLink
        v-if="data.practice_entry === 'practice'"
        :to="'/courses/' + encodeURIComponent(data.course_id) + '/practice'"
      >
        前往课后练习
      </RouterLink>
      <RouterLink
        v-else
        to="/"
      >
        前往我的学习
      </RouterLink>
    </div>
    <template v-else>
      <dl class="profile-metrics profile-surface">
        <div
          v-for="(metric, kind) in behaviors"
          :key="kind"
        >
          <dt>
            <button
              type="button"
              :aria-expanded="details && behavior === kind"
              @click="details = true; showBehavior(kind)"
            >
              {{ metric.label }}
            </button>
          </dt>
          <dd
            v-if="data.behaviors[kind].count === null"
            class="muted"
          >
            暂无可核实记录
          </dd>
          <dd v-else>
            <strong>{{ data.behaviors[kind].count }}</strong> {{ metric.unit }}
          </dd>
        </div>
      </dl>
      <div class="profile-report">
        <section class="profile-surface">
          <header class="profile-card-title">
            <h2>能力表现</h2>
            <span v-if="assessed">已评 {{ assessed }} / {{ data.dimensions.length }} 维</span>
          </header>
          <LearningProfileRadar :axes="data.dimensions" />
          <p v-if="!assessed">
            暂无可归因的独立作答，六个维度待评估。
          </p>
          <p
            v-else-if="data.dimensions.some(axis => axis.evidence_count === 1)"
            class="muted"
          >
            只有一道题的维度仅反映本次作答。
          </p>
          <p
            v-if="assessed && assessed < data.dimensions.length"
            class="muted"
          >
            其余维度仍待评估。
          </p>
          <div
            v-if="data.quiz"
            class="quiz-basis"
          >
            <p v-if="quizCounts">
              基础测验已提交。客观已答 {{ quizCounts.objective_answered }} 道，主观自评 {{ quizCounts.self }} 道，未作答 {{ quizCounts.blank }} 道。
            </p>
            <p v-else>
              基础测验已提交，部分答题记录暂不可核实。
            </p>
            <button
              v-if="data.quiz.detail_state === 'full'"
              type="button"
              @click="drawer = { quizRecord: data.quiz }"
            >
              查看本次测验原题
            </button>
          </div>
          <button
            type="button"
            :aria-expanded="details"
            @click="details = !details"
          >
            <span class="proof-arrow" aria-hidden="true">{{ details ? '▾' : '▸' }}</span>
            {{ details ? '收起分析依据' : '查看分析依据' }}
          </button>
        </section>
        <LearningEvaluation
          :evaluation="data.evaluation"
          :course="data.course_id"
          :time-zone="zone"
          @original="drawer = { record: $event }"
        />
      </div>
      <section
        v-if="details"
        class="profile-surface profile-evidence"
        aria-label="分析依据"
      >
        <h2>分析依据</h2>
        <details
          v-for="axis in data.dimensions"
          :key="axis.ability"
          class="axis-detail"
        >
          <summary>
            <span>{{ abilities[axis.ability] }}</span>
            <span>{{ axis.evidence_count ? '独立答对 ' + axis.correct_count + ' / ' + axis.evidence_count : '待评估' }}</span>
            <span
              v-if="axis.evidence_count"
              class="axis-dots"
              aria-hidden="true"
            >{{ axis.attempts.map(item => item.result === 'correct' ? '●' : '○').join(' ') }}</span>
          </summary>
          <p
            v-if="!axis.evidence_count"
            class="muted"
          >
            暂无独立作答依据。
          </p>
          <ul
            v-else
            class="attempts"
          >
            <li
              v-for="item in axis.attempts"
              :key="item.ref.source + ':' + item.ref.attempt_id"
            >
              <button
                type="button"
                @click="drawer = { record: item.ref }"
              >
                {{ attemptLabel(item) }}
              </button>
            </li>
          </ul>
        </details>
        <nav
          class="profile-actions"
          aria-label="行为依据"
        >
          <button
            v-for="(metric, kind) in behaviors"
            :key="kind"
            type="button"
            :aria-pressed="behavior === kind"
            @click="showBehavior(kind)"
          >
            {{ kind === 'hint' ? '提示后作答' : metric.label }}
          </button>
        </nav>
        <template v-if="behavior">
          <p
            v-if="behavior === 'hint' && data.behaviors.hint.count === null"
            class="muted"
          >
            提示次数暂无可核实记录。已确认的提示后作答单独列出。
          </p>
          <p
            v-if="behaviorLoading"
            role="status"
          >
            正在读取行为依据。
          </p>
          <p
            v-if="behaviorError"
            role="alert"
          >
            行为依据读取失败，可重新选择。
          </p>
          <p
            v-if="behaviorPage && !behaviorPage.items.length"
            class="muted"
          >
            暂无此类记录。
          </p>
          <ul
            v-if="behaviorPage?.items.length"
            class="attempts"
          >
            <li
              v-for="item in behaviorPage.items"
              :key="'topic_id' in item ? item.topic_id : item.ref.source + ':' + item.ref.attempt_id"
            >
              <span v-if="'topic_id' in item">{{ item.name }}</span>
              <button
                v-else
                type="button"
                @click="drawer = { record: item.ref }"
              >
                {{ attemptLabel(item) }}
              </button>
            </li>
          </ul>
          <button
            v-if="behaviorPage?.next_cursor"
            type="button"
            :disabled="behaviorLoading"
            @click="showBehavior(behavior, true)"
          >
            加载更多
          </button>
        </template>
      </section>
      <CourseAnalysisDrawer
        v-if="drawer && active"
        :owner="owner"
        :course="data.course_id"
        :version="data.course_version"
        :record="drawer.record"
        :quiz-record="drawer.quizRecord"
        @close="drawer = undefined"
        @revoked="forbidden"
        @record-unavailable="refresh++"
      />
    </template>
  </section>
</template>

<style scoped>
.learning-profile { display:grid; gap:16px; min-width:0; container-type:inline-size; }
.profile-picker { display: flex; gap: 10px; align-items: center; justify-content: flex-end; }
.profile-picker select { min-width: 0; max-width: min(75%, 360px); font: inherit; padding: 8px; border: 1px solid var(--line, #dce2ed); border-radius: 8px; background: var(--surface, white); color: inherit; }
.profile-surface { min-width: 0; padding: clamp(14px, 3vw, 22px); border: 1px solid var(--line, #dce2ed); border-radius: 14px; background: var(--surface, white); }
.profile-report { display: grid; gap:16px; grid-template-columns:repeat(2,minmax(0,1fr)); align-items:start; }
.profile-metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); row-gap:12px; margin:0; text-align:center; }
.profile-metrics > div + div { border-inline-start:1px solid var(--line); }
.profile-metrics dd { margin:6px 0 0; }
.profile-metrics strong { font-size:clamp(24px,4cqw,34px); font-variant-numeric:tabular-nums; }
.profile-card-title { display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:8px; }
.profile-card-title span { color:var(--muted); font-size:13px; }
h2 { margin: 0 0 10px; font-size: 18px; }
p { line-height: 1.55; }
.muted { color: var(--muted, #536078); }
.quiz-basis { margin-block:12px; padding:8px 12px; border-radius:8px; background:var(--canvas); }
.quiz-basis p { margin:0 0 4px; }
.proof-arrow { display:inline-block; margin-right:4px; }
.profile-surface button { color: var(--accent, #354ab7); font: inherit; padding: 5px 2px; text-align: start; border: 0; background: transparent; cursor: pointer; overflow-wrap: anywhere; }
.profile-surface button[aria-pressed="true"] { font-weight: 650; text-decoration: underline; }
.learning-profile :is(button, select, a, summary):focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 3px; }
.profile-actions { display: flex; flex-wrap: wrap; gap: 9px 18px; margin-top: 16px; }
.axis-detail { border-top: 1px solid var(--line, #dce2ed); }
.axis-detail summary { cursor: pointer; padding-block: 10px; }
.axis-detail summary span { margin-inline: 5px; }
.axis-dots { color: var(--accent, #354ab7); white-space: normal; }
.attempts { padding-inline-start: 23px; }
@container (max-width: 640px) { .profile-report { grid-template-columns: minmax(0, 1fr); } }
@container (max-width:460px) {
  .profile-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .profile-metrics > div:nth-child(odd) { border-inline-start:0; }
}
</style>
