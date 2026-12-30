<script setup lang="ts">
import { computed, inject, nextTick, ref, shallowRef, watch } from 'vue';
import { routerKey } from 'vue-router';
import { levels } from '../api/courseAnalysis';
import { FreeCourseError } from '../api/freeCourses';
import {
  overviewRanges, readLearningOverview, type CourseIntent, type Overview,
  type OverviewCourse, type OverviewRange,
} from '../api/learningOverview';
import LearningTrend from './LearningTrend.vue';
import WorkspaceState from './WorkspaceState.vue';

const props = withDefaults(defineProps<{
  owner: string;
  timeZone?: string;
  active?: boolean;
  filterTarget?: HTMLElement;
}>(), { timeZone: '', active: true });
const emit = defineEmits<{ course: [intent: CourseIntent] }>();
const router = inject(routerKey, undefined);
const overview = ref<HTMLElement>();
const body = ref<HTMLElement>();
// Preserve room for browser scroll restoration while the previous projection is cleared.
const loadingHeight = ref(0);
let launcher: { courseId: string; entry: number | undefined } | undefined;
const range = ref<OverviewRange>('7');
const refresh = ref(0);
const data = shallowRef<Overview>();
const issue = ref<'forbidden' | 'error'>();
const zone = computed(() => props.timeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC');
const dateFormat = computed(() => new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeZone: zone.value }));
const labels = ['熟练掌握', '基本掌握', '初步掌握', '尚未掌握', '待评估'];
const metrics = [
  { key: 'study_days', name: '学习天数', unit: '天' },
  { key: 'active_courses', name: '参与课程', unit: '门' },
  { key: 'completed_exercises', name: '完成练习', unit: '道' },
  { key: 'reviewed_mistakes', name: '复习错题', unit: '道' },
] as const;

function total(values: number[]) {
  return values.reduce((sum, value) => sum + value, 0);
}

function marks(values: number[]) {
  const sum = total(values);
  return levels.map((level, i) => ({
    level, name: labels[i], count: values[i]!,
    style: { '--fraction': sum ? values[i]! / sum : 0, '--inset': i * 10 + 4 + 'px' },
  }));
}

function historyEntry() {
  const position = router?.options.history.state.position;
  return typeof position === 'number' ? position : undefined;
}

function open(course: OverviewCourse) {
  const courseId = course.course_id;
  launcher = { courseId, entry: historyEntry() };
  if (course.action === 'analysis') emit('course', { action: 'analysis', courseId });
  else emit('course', { action: 'resume', courseId, position: course.latest_position });
}

watch(() => [props.owner, zone.value, range.value, refresh.value, props.active] as const, async (next, previous, cleanup) => {
  const [owner, timeZone, period] = next;
  const current = new AbortController();
  cleanup(() => current.abort());
  if (!previous || owner !== previous[0] || timeZone !== previous[1]) {
    loadingHeight.value = 0;
    launcher = undefined;
  } else if (body.value?.offsetHeight) {
    loadingHeight.value = body.value.offsetHeight;
  }
  data.value = undefined;
  issue.value = undefined;
  if (!owner) {
    issue.value = 'forbidden';
    return;
  }
  if (!props.active) return;
  const returning = previous?.[4] === false && launcher?.entry === historyEntry() ? launcher : undefined;
  const previousFocus = document.activeElement;
  if (previous?.[4] === false) launcher = undefined;
  try {
    const result = await readLearningOverview(period, timeZone,
      AbortSignal.any([current.signal, AbortSignal.timeout(15000)]));
    if (current.signal.aborted) return;
    data.value = result;
    await nextTick();
    if (current.signal.aborted) return;
    if (body.value?.offsetHeight) loadingHeight.value = body.value.offsetHeight;
    if (!returning || !result.courses.some(course => course.course_id === returning.courseId)) return;
    const focused = document.activeElement;
    if (focused !== previousFocus && focused?.matches('a, button, input, select, textarea')) return;
    const action = [...(overview.value?.querySelectorAll<HTMLButtonElement>('[data-course-action]') ?? [])]
      .find(button => button.dataset.courseAction === returning.courseId);
    action?.focus({ preventScroll: true });
  } catch (error) {
    if (current.signal.aborted) return;
    const status = error instanceof FreeCourseError ? error.status : 0;
    issue.value = [401, 403, 404].includes(status) ? 'forbidden' : 'error';
    data.value = undefined;
  }
}, { immediate: true, flush: 'sync' });
</script>

<template>
  <section
    ref="overview"
    class="learning-overview"
    aria-label="学习概览"
  >
    <Teleport :to="filterTarget" :disabled="!filterTarget">
      <div v-if="active" class="filters">
        <label v-if="issue !== 'forbidden'">
          <span>时间范围</span>
          <select v-model="range">
            <option
              v-for="option in overviewRanges"
              :key="option.value"
              :value="option.value"
            >{{ option.label }}</option>
          </select>
        </label>
      </div>
    </Teleport>
    <WorkspaceState
      v-if="issue"
      :kind="issue"
      :heading="issue === 'forbidden' ? '无法访问学习概览' : '学习概览读取失败'"
      :detail="issue === 'forbidden' ? '请登录正式账号查看个人学习数据。' : '请重新读取此时间范围的学习数据。'"
      :retry="issue === 'error'"
      @retry="refresh++"
    />
    <WorkspaceState
      v-else-if="!data"
      kind="loading"
      detail="正在读取学习概览。"
      :style="{ minHeight: loadingHeight + 'px' }"
    />
    <div
      v-else
      ref="body"
      class="overview-body"
    >
      <p
        v-if="data.coverage === 'partial' || data.range === 'all'"
        class="coverage"
      >
        {{ data.coverage === 'partial' ? '部分历史记录暂不可查，以下仅统计已核验的记录。' : '全部时间以目前可查的记录为准。' }}
      </p>
      <dl class="surface metrics">
        <div
          v-for="metric in metrics"
          :key="metric.key"
        >
          <dt>{{ metric.name }}</dt>
          <dd><strong>{{ data.totals[metric.key] }}</strong> <span>{{ metric.unit }}</span></dd>
        </div>
      </dl>
      <div class="overview-charts">
        <LearningTrend
          :days="data.days"
          :courses="data.courses"
        />
        <section class="surface">
          <h2>当前掌握情况</h2>
          <p
            v-if="!data.current.distribution"
            class="muted"
          >
            暂无可评估的知识点。
          </p>
          <div
            v-else
            class="mastery-chart"
          >
            <div class="mastery-rings">
              <span
                v-for="mark in marks(data.current.distribution)"
                :key="mark.level"
                class="mastery-ring"
                :class="mark.level"
                :style="mark.style"
                aria-hidden="true"
              ><span
                v-if="mark.count"
                class="mastery-arc"
              /></span>
              <span class="mastery-total">知识点总数<strong>{{ total(data.current.distribution) }}</strong></span>
            </div>
            <ul class="mastery-legend">
              <li
                v-for="mark in marks(data.current.distribution)"
                :key="mark.level"
                :class="mark.level"
              >
                <span class="dot" /><span>{{ mark.name }}</span><strong>{{ mark.count }}</strong>
              </li>
            </ul>
          </div>
        </section>
      </div>
      <section class="surface overview-courses">
        <h2>课程学习情况</h2>
        <p
          v-if="!data.courses.length"
          class="muted"
        >
          暂无可查看的课程学习记录。
        </p>
        <div v-else class="course-table-scroll">
          <table class="course-list">
            <thead>
              <tr>
                <th scope="col">课程名称</th>
                <th scope="col">当前知识点掌握分布</th>
                <th scope="col">完成练习</th>
                <th scope="col">最近学习</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="course in data.courses"
                :key="course.course_id"
                class="course-row"
              >
                <th scope="row">{{ course.title }}</th>
                <td class="course-distribution">
                  <template v-if="course.distribution">
                    <div
                      class="mastery-strip"
                      aria-hidden="true"
                    >
                      <span
                        v-for="mark in marks(course.distribution)"
                        :key="mark.level"
                        :class="mark.level"
                        :style="mark.style"
                      />
                    </div>
                    <ul class="strip-legend">
                      <li
                        v-for="mark in marks(course.distribution)"
                        :key="mark.level"
                        :class="mark.level"
                      >
                        <span class="dot" />{{ mark.name }} {{ mark.count }}
                      </li>
                    </ul>
                  </template>
                  <span
                    v-else
                    class="muted"
                  >{{ course.action === 'resume' ? '共享课程' : '暂无可评估的知识点' }}</span>
                </td>
                <td>{{ course.completed_exercises }} 道</td>
                <td>
                  <time v-if="course.latest_activity" :datetime="course.latest_activity.occurred_at">
                    {{ dateFormat.format(new Date(course.latest_activity.occurred_at)) }}
                  </time>
                  <span v-else>无可核实活动</span>
                  <small v-if="course.action === 'resume' && !course.latest_position && course.latest_activity?.location_status === 'unavailable'">
                    原位置不可用，将打开课程
                  </small>
                </td>
                <td>
                  <button
                    type="button"
                    class="course-action"
                    :data-course-action="course.course_id"
                    :aria-label="(course.action === 'analysis' ? '查看课程分析' : '继续学习') + ' · ' + course.title"
                    @click="open(course)"
                  >
                    {{ course.action === 'analysis' ? '查看课程分析' : '继续学习' }} <span aria-hidden="true">›</span>
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.learning-overview { min-width: 0; container-type: inline-size; font-variant-numeric: tabular-nums; }
.filters { display: flex; align-items: end; justify-content: end; gap: 12px; margin-bottom: 16px; }
.filters label { display: grid; gap: 4px; min-width: 154px; font-size: 13px; color: var(--muted, #536078); }
.filters select {
  appearance: none; min-height: 40px; padding: 7px 30px 7px 12px; cursor: pointer;
  border: 1px solid var(--line, #dce2ed); border-radius: 8px; color: var(--ink, #222e46);
  background: linear-gradient(45deg, transparent 50%, currentColor 50%) right 16px center / 5px 5px no-repeat,
    linear-gradient(135deg, currentColor 50%, transparent 50%) right 11px center / 5px 5px no-repeat var(--surface, #fff);
  font: inherit; font-size: 15px;
}
.filters select:hover { border-color: var(--accent, #354ab7); }
.filters select:focus-visible, .course-action:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 2px; }
.overview-body { display: grid; gap: 16px; }
.coverage { margin: 0; font-size: 13px; color: var(--muted, #536078); }
.surface { padding: clamp(14px, 2cqw, 22px); border: 1px solid var(--line, #dce2ed); border-radius: 12px; background: var(--surface, #fff); }
.muted, dt { color: var(--muted, #536078); }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); margin: 0; text-align: center; }
.metrics > div + div { border-inline-start: 1px solid var(--line, #dce2ed); }
.metrics dt { font-size:13px; }
.metrics dd span { font-size:13px; color:var(--muted); }
dl dd { margin: 0; }
.metrics strong { font-size: clamp(25px, 4cqw, 34px); line-height: 1.3; }
.overview-charts { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); gap: 16px; }
h2 { margin: 0 0 14px; font-size: 18px; }
.mastery-chart { display: grid; grid-template-columns: minmax(122px,1.1fr) minmax(94px,1fr); gap: 12px; align-items: center; }
.mastery-rings { position: relative; display: grid; place-items: center; width: min(100%, 184px); aspect-ratio: 1; margin-inline: auto; }
.mastery-ring { position: absolute; inset: var(--inset); border-radius: 50%; border: 6px solid var(--tint); }
.mastery-arc {
  position: absolute; inset: -6px; border-radius: 50%;
  background: conic-gradient(var(--tone) calc(var(--fraction) * 1turn), transparent 0);
  mask: radial-gradient(closest-side, transparent calc(100% - 6px), #000 calc(100% - 6px));
}
.mastery-total { text-align: center; font-size: 12px; color: var(--muted, #536078); }
.mastery-total strong { display: block; font-size: 25px; line-height: 1.2; color: var(--ink, #222e46); }
.overview-body ul { list-style: none; margin: 0; padding: 0; }
.mastery-legend { display: grid; gap: 6px; font-size: 13px; }
.mastery-legend li { display: grid; grid-template-columns: 7px 1fr auto; gap: 7px; align-items: center; }
.dot { display: inline-block; border-radius: 50%; width: 7px; height: 7px; background: var(--tone); }
.proficient { --tone: #328365; --tint: #e2f2eb; }
.basic { --tone: #4674a8; --tint: #e8eff9; }
.initial { --tone: #a26a24; --tint: #f8eedc; }
.not_mastered { --tone: #b5534a; --tint: #f9e9e6; }
.unassessed { --tone: #69768e; --tint: #edf0f5; }
.course-table-scroll { overflow-x:auto; }
.course-list { border-collapse:collapse; width:100%; min-width:530px; text-align:start; font-size:14px; }
.course-list thead { background:var(--canvas); color:var(--muted); }
.course-list th,.course-list td { padding:10px 9px; border-bottom:1px solid var(--line); text-align:start; overflow-wrap:anywhere; }
.course-list td:nth-child(2) { width:40%; }
.course-list tbody tr:last-child > * { border-bottom:0; }
.course-row:is(:hover,:focus-within) { background:#f7f8ff; }
.course-list small { display:block; color:var(--muted); }
.mastery-strip { display: flex; height:10px; border-radius:6px; overflow: hidden; background: #edf0f5; }
.mastery-strip span { flex: var(--fraction); background: var(--tone); }
.overview-body .strip-legend { display: flex; flex-wrap: wrap; gap: 3px 9px; margin-top: 5px; font-size: 12px; color: var(--muted, #536078); }
.strip-legend li { white-space: nowrap; }
.strip-legend .dot { margin-inline-end: 3px; }
.course-action {
  background: transparent; border: 0; color: var(--accent, #354ab7);
  font: inherit; font-weight: 650; white-space: nowrap; padding: 8px 3px; cursor: pointer;
}
.course-action:hover { text-decoration: underline; text-underline-offset: 3px; }
@container (max-width: 690px) {
  .overview-charts { grid-template-columns:minmax(0,1fr); }
  .mastery-chart { max-width:385px; margin-inline:auto; }
}
@container (max-width: 480px) {
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); row-gap: 12px; }
  .metrics > div:nth-child(odd) { border-inline-start: 0; }
}
@container (max-width: 305px) {
  .mastery-chart { gap: 7px; grid-template-columns: minmax(130px, 1.1fr) minmax(88px, 1fr); }
}
</style>
