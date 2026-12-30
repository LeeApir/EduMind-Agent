<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import {
  activityLabels, readActivityHistory, type HistoryDay, type HistoryFilters, type HistoryItem,
  type OpenHistoryTarget,
} from '../api/activityHistory';
import { FreeCourseError } from '../api/freeCourses';
import { overviewRanges, readLearningOverview, type OverviewCourse } from '../api/learningOverview';
import { practiceModes, type PracticeMode } from '../api/personalizedPractice';
import { routerKey } from 'vue-router';
import WorkspaceState from './WorkspaceState.vue';

const props = withDefaults(defineProps<{
  owner: string;
  timeZone?: string;
  active?: boolean;
  openTarget?: OpenHistoryTarget;
}>(), { timeZone: '', active: true, openTarget: undefined });

const router = inject(routerKey, undefined);
const course = ref<HistoryFilters['course']>('');
const type = ref<HistoryFilters['type']>('');
const range = ref<HistoryFilters['range']>('30');
const zone = computed(() => props.timeZone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC');
const formatTime = computed(() => new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: zone.value,
}));
const formatDay = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'long', timeZone: 'UTC' });
const activityIcons = {
  classroom: 'M3 4h14v9H3z M10 13v3 M7 16h6 M9 7l3 1.5L9 10z',
  handout: 'M5 3h10v14H5z M8 7h4 M8 10h4 M8 13h3',
  quiz: 'M5 4h10v13H5z M8 4V2h4v2 M8 10l1.5 1.5L13 8',
  practice: 'M4 15l1-4L13 3l3 3-8 8z M11 5l3 3 M4 17h12',
  review: 'M5 6a6 6 0 1 1-1 7 M5 3v4H2 M10 7v4l2 1',
} satisfies Record<HistoryItem['type'], string>;
const groups = shallowRef<HistoryDay[]>([]);
const courses = shallowRef<Pick<OverviewCourse, 'course_id' | 'title'>[]>([]);
const nextCursor = ref<string | null>(null);
const snapshot = ref('');
const issue = ref<'forbidden' | 'error'>();
const loading = ref(false);
const verifying = ref(false);
const moreError = ref(false);
const optionsError = ref(false);
const notice = ref('');
const opening = ref<string>();
const targetError = ref<string>();
const panel = ref<HTMLElement>();
let listRequest: AbortController | undefined;
let optionsRequest: AbortController | undefined;
let targetRequest: AbortController | undefined;
let remembered: HTMLElement | undefined;
let focusKey: string | undefined;
let scroll: number | undefined;
let returningFromTarget = false;
let loadedPages = 0;

function key(item: HistoryItem) {
  return item.type + ':' + item.activity_id;
}

function clearRows() {
  groups.value = [];
  loadedPages = 0;
  nextCursor.value = null;
  snapshot.value = '';
  moreError.value = false;
  targetError.value = undefined;
  remembered = undefined;
  focusKey = undefined;
  scroll = undefined;
  returningFromTarget = false;
}

function stopTarget() {
  targetRequest?.abort();
  opening.value = undefined;
}

function forbidden() {
  listRequest?.abort();
  optionsRequest?.abort();
  stopTarget();
  clearRows();
  notice.value = '';
  courses.value = [];
  optionsError.value = false;
  loading.value = verifying.value = false;
  issue.value = 'forbidden';
}

function denied(error: unknown) {
  return error instanceof FreeCourseError && [401, 403, 404].includes(error.status);
}

function requestSignal(request: AbortController) {
  return AbortSignal.any([request.signal, AbortSignal.timeout(15000)]);
}

async function loadCourses() {
  optionsRequest?.abort();
  optionsError.value = false;
  const current = optionsRequest = new AbortController();
  try {
    // The overview's authorized course list is independent of the selected time range.
    const data = await readLearningOverview('7', zone.value, requestSignal(current));
    if (current.signal.aborted) return;
    courses.value = data.courses.map(({ course_id, title }) => ({ course_id, title }));
    if (course.value && !courses.value.some(row => row.course_id === course.value)) course.value = '';
  } catch (error) {
    if (current.signal.aborted) return;
    if (denied(error)) forbidden();
    else optionsError.value = true;
  }
}

function mergeDays(existing: HistoryDay[], incoming: HistoryDay[]) {
  const days = new Map(existing.map(day => [day.day, day.items]));
  const seen = new Set(existing.flatMap(day => day.items.map(key)));
  for (const day of incoming) {
    const added = day.items.filter(item => {
      const id = key(item);
      if (seen.has(id)) return false;
      seen.add(id);
      return true;
    });
    if (added.length) days.set(day.day, [...(days.get(day.day) ?? []), ...added]);
  }
  return [...days].map(([day, items]) => ({ day, items }));
}

async function load(cursor?: string) {
  listRequest?.abort();
  const current = listRequest = new AbortController();
  loading.value = true;
  moreError.value = false;
  issue.value = undefined;
  if (!cursor) clearRows();
  try {
    const result = await readActivityHistory({ course: course.value, type: type.value, range: range.value },
      zone.value, requestSignal(current), cursor);
    if (current.signal.aborted) return;
    if (cursor && (snapshot.value !== result.as_of || cursor === result.next_cursor)) {
      throw new FreeCourseError(409, 'CURSOR_STALE');
    }
    snapshot.value = result.as_of;
    groups.value = mergeDays(groups.value, result.days);
    ++loadedPages;
    nextCursor.value = result.next_cursor;
  } catch (error) {
    if (current.signal.aborted) return;
    if (denied(error)) forbidden();
    else if (cursor && error instanceof FreeCourseError && error.code === 'CURSOR_STALE') {
      notice.value = '记录已更新，已重新读取列表。';
      void revalidate();
    } else if (cursor) moreError.value = true;
    else issue.value = 'error';
  } finally {
    if (!current.signal.aborted) loading.value = false;
  }
}

function rememberFocus() {
  const element = document.activeElement;
  if (element instanceof HTMLElement && panel.value?.contains(element)) {
    remembered = element;
    focusKey = element.dataset.historyFocus;
  }
}

function remember() {
  rememberFocus();
  scroll = window.scrollY;
}

function restorePosition() {
  if (scroll !== undefined && scroll !== window.scrollY) window.scrollTo(0, scroll);
  if (!remembered) return;
  const matching = focusKey && [...(panel.value?.querySelectorAll<HTMLElement>('[data-history-focus]') ?? [])]
    .find(element => element.dataset.historyFocus === focusKey);
  const target = panel.value?.contains(remembered) ? remembered
    : matching || panel.value?.querySelector<HTMLElement>('select');
  target?.focus({ preventScroll: true });
}

async function revalidate(unavailable?: string) {
  optionsRequest?.abort();
  listRequest?.abort();
  const current = listRequest = new AbortController();
  verifying.value = true;
  loading.value = false;
  issue.value = undefined;
  optionsError.value = moreError.value = false;
  const limit = Math.max(1, loadedPages);
  const signal = requestSignal(current);
  try {
    const options = await readLearningOverview('7', zone.value, signal);
    if (current.signal.aborted) return;
    const allowed = options.courses.map(({ course_id, title }) => ({ course_id, title }));
    const selected = allowed.some(row => row.course_id === course.value) ? course.value : '';
    const pageLimit = selected === course.value ? limit : 1;
    const filters = { course: selected, type: type.value, range: range.value };
    // Rebuild the previously loaded prefix from a fresh snapshot without exposing old rows.
    let page = await readActivityHistory(filters, zone.value, signal);
    const asOf = page.as_of;
    let rows = mergeDays([], page.days);
    let pages = 1;
    while (pages < pageLimit && page.next_cursor && !current.signal.aborted) {
      const cursor = page.next_cursor;
      page = await readActivityHistory(filters, zone.value, signal, cursor);
      if (page.as_of !== asOf || page.next_cursor === cursor) throw new FreeCourseError(409, 'CURSOR_STALE');
      rows = mergeDays(rows, page.days);
      ++pages;
    }
    if (current.signal.aborted) return;
    if (course.value !== selected) notice.value = '原选课程不可用，已显示当前可查看的记录。';
    course.value = selected;
    courses.value = allowed;
    groups.value = rows;
    nextCursor.value = page.next_cursor;
    snapshot.value = asOf;
    loadedPages = pages;
    if (unavailable) targetError.value = unavailable;
    // Let the filter watcher see any automatic selection change while validation is still active.
    await nextTick();
  } catch (error) {
    if (current.signal.aborted) return;
    if (denied(error)) forbidden();
    else {
      groups.value = [];
      courses.value = [];
      nextCursor.value = null;
      issue.value = 'error';
    }
  } finally {
    if (!current.signal.aborted) {
      verifying.value = false;
      await nextTick();
      if (!current.signal.aborted && props.active) restorePosition();
    }
  }
}

function openLegacy(event: MouseEvent) {
  if (!router || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  remember();
  returningFromTarget = true;
  void router.push('/history');
}

async function open(item: HistoryItem) {
  if (!item.locator || !props.openTarget || opening.value || verifying.value) return;
  remember();
  returningFromTarget = true;
  targetError.value = undefined;
  const current = targetRequest = new AbortController();
  opening.value = key(item);
  try {
    const opened = await props.openTarget({
      courseId: item.course_id, courseVersion: item.course_version, shared: item.shared, locator: item.locator,
    }, requestSignal(current));
    if (!opened && !current.signal.aborted) {
      returningFromTarget = false;
      void revalidate(key(item));
    }
  } catch (error) {
    if (!current.signal.aborted) {
      if (error instanceof FreeCourseError && [401, 403].includes(error.status)) forbidden();
      else {
        returningFromTarget = false;
        if (error instanceof FreeCourseError && [404, 409, 410].includes(error.status)) void revalidate(key(item));
        else targetError.value = key(item);
      }
    }
  } finally {
    if (!current.signal.aborted) opening.value = undefined;
  }
}

function summary(item: HistoryItem) {
  const locator = item.locator;
  if (item.type === 'classroom') {
    const scene = locator?.kind === 'classroom' ? locator.scene_index : undefined;
    const count = locator?.kind === 'classroom' ? locator.scene_count : undefined;
    return scene ? '第 ' + scene + (count ? '/' + count : '') + ' 幕' : '';
  }
  if (locator?.kind === 'handout') {
    const chapters: Record<string, string> = {
      title: '讲义首页', core: '核心知识', cases: '详细案例', summary: '小结与思考',
      reading: '拓展阅读', 'preset-demo': '预设教学演示',
    };
    return chapters[locator.anchor] ?? '已读章节';
  }
  if (item.results) {
    const labels = { correct: '答对', incorrect: '答错', self: '待自评', blank: '未答' } as const;
    const result = Object.entries(labels).flatMap(([value, label]) => {
      const amount = item.results?.[value as keyof typeof labels];
      return amount ? [label + ' ' + amount + ' 题'] : [];
    }).join('，');
    const mode = item.mode && Object.hasOwn(practiceModes, item.mode)
      ? practiceModes[item.mode as PracticeMode] : undefined;
    return [mode, result].filter(Boolean).join(' · ');
  }
  return '';
}

function actionLabel(type: HistoryItem['type']) {
  return { classroom: '继续学习', handout: '继续阅读', quiz: '查看解析',
    practice: '查看解析', review: '查看记录' }[type];
}

watch(() => props.owner, () => {
  listRequest?.abort();
  optionsRequest?.abort();
  stopTarget();
  clearRows();
  courses.value = [];
  optionsError.value = verifying.value = false;
  issue.value = undefined;
  course.value = type.value = '';
  range.value = '30';
  notice.value = '';
}, { flush: 'sync' });
watch([() => props.owner, zone], ([owner]) => {
  if (owner) void loadCourses();
}, { immediate: true });
watch([() => props.owner, zone, course, type, range], ([owner]) => {
  if (verifying.value) return;
  stopTarget();
  notice.value = '';
  if (owner) void load();
  else forbidden();
}, { immediate: true });
watch(() => props.active, visible => {
  if (!visible) {
    if (props.owner && !returningFromTarget) remember();
    listRequest?.abort();
    optionsRequest?.abort();
    stopTarget();
    return;
  }
  returningFromTarget = false;
  if (props.owner) void revalidate();
}, { flush: 'pre' });
onBeforeUnmount(() => {
  listRequest?.abort();
  optionsRequest?.abort();
  stopTarget();
});
</script>

<template>
  <section
    ref="panel"
    class="activity-history"
    aria-label="学习记录"
    @focusin="rememberFocus"
  >
    <header class="history-tools">
      <div
        v-if="issue !== 'forbidden'"
        class="history-filters"
      >
        <label>课程
          <select
            v-model="course"
            :disabled="verifying"
            aria-label="课程"
          >
            <option value="">全部课程</option>
            <option
              v-for="row in verifying ? [] : courses"
              :key="row.course_id"
              :value="row.course_id"
            >{{ row.title }}</option>
          </select>
        </label>
        <label>活动类型
          <select
            v-model="type"
            :disabled="verifying"
            aria-label="活动类型"
          >
            <option value="">全部活动</option>
            <option
              v-for="(label, value) in activityLabels"
              :key="value"
              :value="value"
            >{{ label }}</option>
          </select>
        </label>
        <label>时间范围
          <select
            v-model="range"
            :disabled="verifying"
            aria-label="时间范围"
          >
            <option
              v-for="option in overviewRanges"
              :key="option.value"
              :value="option.value"
            >{{ option.label }}</option>
          </select>
        </label>
      </div>
      <a
        href="/history"
        @click="openLegacy"
      >查看原有记录 ›</a>
    </header>
    <p
      v-if="notice"
      role="status"
    >
      {{ notice }}
    </p>
    <p
      v-if="optionsError"
      role="status"
      class="filter-error"
    >
      课程筛选暂不可用。
      <button
        type="button"
        @click="loadCourses"
      >
        重试
      </button>
    </p>
    <WorkspaceState
      v-if="issue"
      :kind="issue"
      :heading="issue === 'forbidden' ? '无法访问学习记录' : '学习记录读取失败'"
      :detail="issue === 'forbidden' ? '请登录正式账号查看个人学习记录。' : '请重新读取当前筛选条件下的记录。'"
      :retry="issue === 'error'"
      @retry="revalidate()"
    />
    <WorkspaceState
      v-else-if="verifying || (!groups.length && loading)"
      kind="loading"
      detail="正在读取学习记录。"
    />
    <WorkspaceState
      v-else-if="!groups.length"
      kind="empty"
      heading="没有符合条件的学习记录"
      detail="可切换课程、活动类型或时间范围。"
    />
    <section
      v-else
      class="history-timeline"
      aria-label="学习活动时间线"
    >
      <section
        v-for="group in groups"
        :key="group.day"
        class="history-date"
      >
        <h2><time :datetime="group.day">{{ formatDay.format(new Date(group.day + 'T00:00:00Z')) }}</time></h2>
        <ol>
          <li
            v-for="item in group.items"
            :key="key(item)"
            class="activity-row"
          >
            <time
              class="activity-time"
              :datetime="item.tail_at"
            >{{ formatTime.format(new Date(item.tail_at)) }}</time>
            <div class="activity-content">
              <h3>
                <svg
                  aria-hidden="true"
                  viewBox="0 0 20 20"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.5"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path :d="activityIcons[item.type]" />
                </svg>
                {{ activityLabels[item.type] }}
              </h3>
              <p>
                {{ item.title }}<span v-if="summary(item)"> · {{ summary(item) }}</span>
              </p>
              <p
                v-if="!item.locator || targetError === key(item)"
                :role="targetError === key(item) ? 'alert' : undefined"
                class="location-unavailable"
              >
                原位置不可用。
              </p>
            </div>
            <button
              v-if="item.locator && openTarget && targetError !== key(item)"
              type="button"
              class="activity-link"
              :data-history-focus="key(item)"
              :aria-label="actionLabel(item.type) + ' · ' + item.title + ' · ' + formatTime.format(new Date(item.tail_at))"
              :aria-disabled="opening !== undefined"
              @click="open(item)"
            >
              {{ opening === key(item) ? '正在打开…' : actionLabel(item.type) }} <span aria-hidden="true">›</span>
            </button>
          </li>
        </ol>
      </section>
      <div
        v-if="moreError || nextCursor"
        class="history-more"
      >
        <p
          v-if="moreError"
          role="alert"
        >
          读取更多记录失败，可重试。
        </p>
        <button
          v-if="nextCursor"
          type="button"
          class="secondary"
          data-history-focus="load-more"
          :aria-disabled="loading"
          @click="!loading && load(nextCursor)"
        >
          {{ loading ? '正在读取…' : '加载更多记录' }}
        </button>
      </div>
    </section>
  </section>
</template>

<style scoped>
.activity-history { min-width: 0; container-type: inline-size; }
.history-tools { display: flex; flex-wrap: wrap; align-items: end; justify-content: space-between; gap: 12px 20px; margin-bottom: 16px; padding: 16px; border: 1px solid var(--line, #dce2ed); border-radius: 12px; background: var(--surface, #fff); }
.history-filters { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; flex: 1 1 510px; max-width: 550px; }
.history-filters label { display: grid; min-width: 0; gap: 4px; font-size: 13px; color: var(--muted, #536078); }
.history-filters select {
  appearance: none; min-height: 41px; width: 100%; padding: 7px 29px 7px 12px; cursor: pointer;
  white-space: nowrap; text-overflow: ellipsis;
  border: 1px solid var(--line, #dce2ed); border-radius: 8px; color: var(--ink, #222e46);
  background: linear-gradient(45deg, transparent 50%, currentColor 50%) right 16px center / 5px 5px no-repeat,
    linear-gradient(135deg, currentColor 50%, transparent 50%) right 11px center / 5px 5px no-repeat var(--surface, #fff);
  font: inherit; font-size: 14px;
}
.history-filters select:hover { border-color: var(--accent, #354ab7); }
.history-tools a, .activity-link { color: var(--accent, #354ab7); text-underline-offset: 3px; }
.history-tools a { padding: 8px 0; font-size: 13px; }
.history-tools a:focus-visible, button:focus-visible, select:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 2px; }
.history-timeline { padding: clamp(13px, 3cqi, 22px); border: 1px solid var(--line, #dce2ed); border-radius: 14px; background: var(--surface, #fff); }
.history-date + .history-date { margin-top: 22px; }
.history-date h2 { margin: 0 0 10px; font-size: 17px; }
.history-date ol { padding: 0; margin: 0 0 0 5px; list-style: none; border-inline-start: 2px solid var(--line, #dce2ed); }
.activity-row { position: relative; display: grid; grid-template-columns: 55px minmax(0, 1fr) auto; gap: 10px; align-items: start; padding: 9px 0 11px 17px; }
.activity-row::before { content: ''; position: absolute; top: 16px; inset-inline-start: -5px; width: 8px; height: 8px; border-radius: 50%; background: var(--accent, #354ab7); box-shadow: 0 0 0 3px var(--surface, #fff); }
.activity-time, .activity-content p { color: var(--muted, #536078); font-size: 13px; }
.activity-time { font-variant-numeric: tabular-nums; padding-top: 2px; }
.activity-content { min-width: 0; overflow-wrap: anywhere; }
.activity-content h3 { display: flex; align-items: center; gap: 6px; margin: 0; font-size: 15px; }
.activity-content h3 svg { width: 17px; height: 17px; flex: none; color: var(--accent, #354ab7); }
.activity-content p { margin: 3px 0 0; }
.activity-content .location-unavailable { color: var(--warning, #81531c); }
.activity-link { background: transparent; border: 0; padding: 5px; font: inherit; font-size: 13px; font-weight: 650; white-space: nowrap; cursor: pointer; }
.activity-link:hover { text-decoration: underline; }
.history-more { margin-top: 12px; }
.filter-error { margin-block: 12px; }
@container (max-width: 460px) {
  .history-filters { gap: 8px; }
  .activity-row { grid-template-columns: 38px minmax(0, 1fr); gap: 4px 8px; padding-inline-start: 12px; }
  .activity-link { grid-column: 2; justify-self: start; padding-inline-start: 0; }
}
@container (max-width: 340px) {
  .history-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
