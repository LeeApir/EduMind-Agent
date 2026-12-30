<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, shallowRef, useId, watch } from 'vue';
import { routeLocationKey } from 'vue-router';
import {
  mistakeDifficulties, mistakeKinds, MistakesReadError, readMistakes,
  type MistakeEntry, type MistakeGroup, type MixedMistake,
} from '../api/mistakes';
import MistakeDetail from './MistakeDetail.vue';
import PersonalizedPractice from './PersonalizedPractice.vue';
import WorkspaceState from './WorkspaceState.vue';

const props = defineProps<{ owner: string | null; mixed?: boolean }>();
const slots = defineSlots<{ variant?(props: { entry: MistakeEntry; refresh: () => void }): unknown }>();
const bookId = useId();
const tabs = [{ id:'book', label:'全部错题' }, { id:'practice', label:'个性化练习' }] as const;
type Tab = typeof tabs[number]['id'];
const active = ref<Tab>('book');
const practiceOpened = ref(false);

function activate(tab: Tab) {
  active.value = tab;
  if (tab === 'practice') practiceOpened.value = true;
}

function moveTab(event: KeyboardEvent) {
  if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
  event.preventDefault();
  const next = event.key === 'Home' ? 'book' : event.key === 'End' ? 'practice'
    : active.value === 'book' ? 'practice' : 'book';
  activate(next);
  void nextTick(() => document.getElementById(bookId + '-' + next + '-tab')?.focus());
}
const opened = ref(new Set<string>());
const statusSelect = ref<HTMLSelectElement>();
const notice = ref('');

const groups = shallowRef<MistakeGroup<MixedMistake>[]>();
const issue = ref<'forbidden' | 'invalid' | 'error'>();
const route = inject(routeLocationKey, undefined);
const requestedCourse = computed(() => route?.name === 'mistakes' && typeof route.query.course === 'string'
  ? route.query.course : '');
const course = ref(requestedCourse.value);
const topic = ref('');
const kind = ref<'' | MistakeEntry['kind']>('');
const difficulty = ref<'' | MistakeEntry['difficulty']>('');
const consolidated = ref<'false' | 'true' | ''>('false');
let request: AbortController | undefined;

function entryKey(entry: MixedMistake) {
  if (entry.origin === 'personalized') return 'personalized:' + entry.attempt_id;
  return [entry.course_id, entry.submission_id, entry.question_id, entry.origin].join(':');
}

function toggle(entry: MixedMistake) {
  const key = entryKey(entry);
  if (opened.value.has(key)) opened.value.delete(key);
  else opened.value.add(key);
}

function topicKey(version: string, id: string) {
  return version + ':' + id;
}

const topics = computed(() => {
  const entries = groups.value?.find(group => group.course_id === course.value)?.entries ?? [];
  const options = new Map<string, { name: string; version: string }>();
  for (const entry of entries) {
    for (const item of entry.topics) {
      options.set(topicKey(entry.course_version, item.id), { name: item.name, version: entry.course_version });
    }
  }
  return options;
});
const multipleTopicVersions = computed(() => new Set([...topics.value.values()].map(option => option.version)).size > 1);

const matches = computed(() => (groups.value ?? [])
  .filter(group => !course.value || course.value === group.course_id)
  .map(group => ({
    ...group,
    entries: group.entries.filter(entry => (
      (!topic.value || entry.topics.some(item => topicKey(entry.course_version, item.id) === topic.value))
      && (!kind.value || entry.kind === kind.value)
      && (!difficulty.value || entry.difficulty === difficulty.value)
    )),
  }))
  .filter(group => group.entries.length));

function resetFilters(status: typeof consolidated.value = 'false') {
  course.value = '';
  topic.value = '';
  kind.value = '';
  difficulty.value = '';
  consolidated.value = status;
}

async function load(preserve = false) {
  request?.abort();
  if (!preserve) {
    groups.value = undefined;
    opened.value.clear();
  }
  notice.value = '';
  issue.value = undefined;
  if (!props.owner) {
    issue.value = 'forbidden';
    return;
  }
  const current = request = new AbortController();
  try {
    const selected = consolidated.value;
    const result = await readMistakes(selected === '' ? undefined : selected === 'true',
      AbortSignal.any([current.signal, AbortSignal.timeout(15000)]), Boolean(props.mixed));
    if (current.signal.aborted) return;
    groups.value = result;
    if (preserve) {
      const visible = new Set(result.flatMap(group => group.entries.map(entryKey)));
      for (const key of opened.value) if (!visible.has(key)) opened.value.delete(key);
    }
    if (!result.some(group => group.course_id === course.value)
      && course.value !== requestedCourse.value) course.value = '';
    if (!topics.value.has(topic.value)) topic.value = '';
  } catch (failure) {
    if (current.signal.aborted) return;
    groups.value = undefined;
    opened.value.clear();
    const status = failure instanceof MistakesReadError ? failure.status : 0;
    issue.value = status === 401 || status === 403 ? 'forbidden'
      : status === 404 || status === 409 ? 'invalid' : 'error';
  }
}

function updateEntry(entry: MixedMistake) {
  if (!groups.value) return;
  const key = entryKey(entry);
  const leaving = consolidated.value !== '' && String(entry.consolidated) !== consolidated.value;
  groups.value = groups.value.map(group => ({
    ...group,
    entries: leaving ? group.entries.filter(item => entryKey(item) !== key)
      : group.entries.map(item => entryKey(item) === key && item.revision <= entry.revision ? entry : item),
  })).filter(group => group.entries.length);
  if (leaving) {
    if (entry.course_id === course.value && !groups.value.some(group => group.course_id === course.value)) course.value = '';
    if (!topics.value.has(topic.value)) topic.value = '';
    opened.value.delete(key);
    notice.value = entry.consolidated ? '已标记巩固，可在「已巩固」中查看。' : '已移回待巩固。';
    void nextTick(() => statusSelect.value?.focus());
  }
}

watch([() => props.owner, () => props.mixed], () => {
  active.value = 'book';
  practiceOpened.value = false;
}, { flush:'sync' });
watch(issue, value => {
  if (value === 'forbidden') {
    active.value = 'book';
    practiceOpened.value = false;
  }
});
watch(course, () => { topic.value = ''; }, { flush: 'sync' });
watch([() => props.owner, requestedCourse], () => {
  resetFilters();
  course.value = requestedCourse.value;
}, { flush: 'sync' });
watch([() => props.owner, consolidated], () => load(), { immediate: true });
onBeforeUnmount(() => request?.abort());
</script>

<template>
  <main class="page-view mistake-book">
    <header class="book-heading">
      <h1>错题本</h1>
      <div
        v-if="mixed && owner"
        role="tablist"
        aria-label="错题本页面"
        @keydown="moveTab"
      >
        <button
          v-for="tab in tabs"
          :id="bookId + '-' + tab.id + '-tab'"
          :key="tab.id"
          type="button"
          role="tab"
          :aria-selected="active === tab.id"
          :aria-controls="bookId + '-' + tab.id"
          :tabindex="active === tab.id ? 0 : -1"
          @click="activate(tab.id)"
        >
          {{ tab.label }}
        </button>
      </div>
    </header>
    <section
      v-if="mixed && owner"
      v-show="active === 'practice'"
      :id="bookId + '-practice'"
      role="tabpanel"
      :aria-labelledby="bookId + '-practice-tab'"
    >
      <PersonalizedPractice
        v-if="practiceOpened"
        :key="owner"
        :owner="owner"
        embedded
        @saved="load(true)"
      />
    </section>
    <div
      v-show="active === 'book'"
      :id="bookId + '-book'"
      :role="mixed && owner ? 'tabpanel' : undefined"
      :aria-labelledby="mixed && owner ? bookId + '-book-tab' : undefined"
    >
      <WorkspaceState
        v-if="issue"
        :kind="issue"
        :heading="issue === 'forbidden' ? '请登录后查看错题本' : issue === 'invalid' ? '错题本内容已失效' : '错题本读取失败'"
        :detail="issue === 'forbidden' ? '错题记录仅对本人正式账号开放。'
          : issue === 'invalid' ? '请重新读取最新记录。' : '暂时无法获取错题记录，请重试。'"
        :retry="issue !== 'forbidden'"
        @retry="load"
      />
      <template v-else>
        <div
          class="surface mistake-filters"
          role="group"
          aria-label="筛选错题"
        >
          <label>课程
            <select v-model="course">
              <option value="">全部课程</option>
              <option
                v-if="course && !groups?.some(group => group.course_id === course)"
                :value="course"
              >所选课程</option>
              <option
                v-for="group in groups ?? []"
                :key="group.course_id"
                :value="group.course_id"
              >{{ group.title }}</option>
            </select>
          </label>
          <label>知识点
            <select
              v-model="topic"
              :disabled="!topics.size"
            >
              <option value="">{{ course ? '全部知识点' : '请先选择课程' }}</option>
              <option
                v-for="[key, item] in topics"
                :key="key"
                :value="key"
              >{{ item.name }}{{ multipleTopicVersions ? ' · 版本 ' + item.version : '' }}</option>
            </select>
          </label>
          <label>题型
            <select v-model="kind">
              <option value="">全部题型</option>
              <option
                v-for="(name, value) in mistakeKinds"
                :key="value"
                :value="value"
              >{{ name }}</option>
            </select>
          </label>
          <label>难度
            <select v-model="difficulty">
              <option value="">全部难度</option>
              <option
                v-for="level in mistakeDifficulties"
                :key="level"
              >{{ level }}</option>
            </select>
          </label>
          <label>巩固状态
            <select
              ref="statusSelect"
              v-model="consolidated"
            >
              <option value="false">待巩固</option>
              <option value="true">已巩固</option>
              <option value="">全部状态</option>
            </select>
          </label>
        </div>
        <p
          v-if="notice"
          role="status"
        >
          {{ notice }}
        </p>
        <WorkspaceState
          v-if="!groups"
          kind="loading"
          detail="正在读取错题记录。"
        />
        <WorkspaceState
          v-else-if="!groups.length"
          kind="empty"
          :heading="consolidated === 'false' ? '没有待巩固的错题'
            : consolidated === 'true' ? '没有已巩固的错题' : '错题本还没有记录'"
          :detail="consolidated ? '可切换巩固状态查看其他记录。' : '完成基础测验后，可在这里复习收录的错题。'"
        />
        <WorkspaceState
          v-else-if="!matches.length"
          kind="empty"
          heading="没有符合筛选条件的错题"
          detail="试试更换筛选条件，或查看全部状态。"
          retry
          retry-label="清除筛选"
          @retry="resetFilters('')"
        />
        <details
          v-for="(group, index) in matches"
          :key="group.course_id"
          class="surface mistake-course"
          :open="index === 0"
        >
          <summary>
            <span
              class="mistake-chevron"
              aria-hidden="true"
            />
            <span class="mistake-course-title">{{ group.title }}</span>
            <span class="mistake-course-count">{{ group.entries.length }} 题</span>
          </summary>
          <ul class="mistake-entries">
            <li
              v-for="entry in group.entries"
              :key="entryKey(entry)"
            >
              <button
                type="button"
                class="mistake-question"
                :aria-expanded="opened.has(entryKey(entry))"
                :aria-controls="bookId + '-' + entryKey(entry)"
                @click="toggle(entry)"
              >
                <span
                  class="mistake-chevron"
                  aria-hidden="true"
                />
                <span>
                  <span class="mistake-prompt">{{ entry.prompt }}</span>
                  <span class="mistake-meta">
                    {{ mistakeKinds[entry.kind] }}{{ entry.topics.length ? ' · ' + entry.topics.map(item => item.name).join('、') : '' }}
                  </span>
                </span>
                <span class="mistake-attempts">{{ entry.incorrect_count ? '答错 ' + entry.incorrect_count + ' 次' : '已收藏' }}</span>
              </button>
              <div :id="bookId + '-' + entryKey(entry)">
                <MistakeDetail
                  v-if="owner && opened.has(entryKey(entry))"
                  :key="owner"
                  :entry="entry"
                  :owner="owner"
                  @updated="updateEntry"
                  @revoked="load"
                >
                  <template
                    v-if="slots.variant"
                    #variant="{ entry: source }"
                  >
                    <slot
                      name="variant"
                      :entry="source"
                      :refresh="() => load(true)"
                    />
                  </template>
                </MistakeDetail>
              </div>
            </li>
          </ul>
        </details>
      </template>
    </div>
  </main>
</template>

<style scoped>
.mistake-book { max-width:1240px; padding:clamp(20px,3vw,38px) clamp(16px,3vw,40px) 48px; }
.book-heading { display:flex; align-items:end; justify-content:space-between; flex-wrap:wrap; gap:8px 16px; margin:0 0 20px; border-bottom:1px solid var(--line); }
.book-heading h1 { margin:0 0 10px; font:750 clamp(26px,3vw,34px)/1.35 system-ui,sans-serif; }
.book-heading [role=tablist] { display:flex; gap:18px; }
.book-heading [role=tab] { padding:9px 4px; border:0; border-bottom:3px solid transparent; background:none; color:var(--muted); }
.book-heading [aria-selected=true] { border-color:var(--accent); color:var(--accent); font-weight:700; }
.mistake-book :deep(.workspace-state) { margin: 16px 0 0; }
.mistake-filters {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap:12px;
  padding:16px;
  margin-bottom:18px;
}
.mistake-filters label { display:grid; gap:5px; min-width:0; color:var(--muted); font-size:13px; }
.mistake-filters select {
  width: 100%;
  min-width: 0;
  min-height: 44px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 12px;
  background: var(--surface);
  color: var(--ink);
  font-weight: 400;
  font-size:14px;
}
.mistake-filters select:not(:disabled):hover { border-color: var(--accent); }
.mistake-filters select:disabled { color: var(--muted); background: var(--canvas); }
@supports (appearance: base-select) {
  .mistake-filters select, .mistake-filters select::picker(select) { appearance: base-select; }
  .mistake-filters select::picker(select) {
    border: 1px solid var(--line);
    border-radius: 8px;
    margin: 4px 0;
    background: var(--surface);
    color: var(--ink);
    box-shadow: 0 8px 22px color-mix(in srgb, var(--ink), transparent 86%);
  }
  .mistake-filters option { padding: 8px 12px; }
  .mistake-filters option:is(:checked, :hover, :focus-visible) { background: var(--accent-soft); color: var(--accent); }
}
.mistake-course { padding: 0; overflow-wrap: anywhere; }
.mistake-course + .mistake-course { margin-top: 12px; }
.mistake-course summary {
  cursor: pointer;
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px;
  min-height: 56px;
  border-radius: inherit;
  padding: 12px 20px;
  list-style: none;
}
.mistake-course summary::-webkit-details-marker { display: none; }
.mistake-course summary:is(:hover, :focus-visible) { background: var(--accent-soft); color: var(--accent); }
.mistake-filters select:focus-visible, .mistake-course summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.mistake-chevron {
  justify-self: center;
  width: 9px;
  height: 9px;
  border: solid currentColor;
  border-width: 0 2px 2px 0;
  transform: rotate(-45deg);
}
.mistake-course[open] > summary .mistake-chevron, .mistake-question[aria-expanded=true] .mistake-chevron { transform: translateY(-2px) rotate(45deg); }
.mistake-course-title { font-size: 17px; font-weight: 680; }
.mistake-course-count, .mistake-meta, .mistake-attempts { color: var(--muted); font-size: 13px; }
.mistake-entries { margin: 0; padding: 0 20px; list-style: none; }
.mistake-entries > li { padding: 6px 0; border-top: 1px solid var(--line); }
.mistake-question {
  display: grid;
  grid-template-columns: 14px minmax(0, 1fr) auto;
  align-items: baseline;
  gap: 10px;
  width: 100%;
  padding: 8px 4px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ink);
  text-align: start;
}
.mistake-question:is(:hover, :focus-visible) { background: var(--accent-soft); color: var(--accent); }
.mistake-prompt, .mistake-question .mistake-meta { display: block; }
.mistake-question .mistake-meta { margin-top: 3px; }
.mistake-prompt { font-weight:650; white-space:pre-wrap; }
.mistake-attempts { white-space: nowrap; }
@media (max-width: 720px) {
  .mistake-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .mistake-course summary, .mistake-entries { padding-inline: 14px; }
}
</style>
