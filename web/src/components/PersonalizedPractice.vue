<script setup lang="ts">
import { automaticHint } from '../lessons/generationStatus';
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, useId, watch } from 'vue';
import CourseMasterySummary from './CourseMasterySummary.vue';
import { SessionError } from '../api/auth';
import type { QuizAnswer, QuizQuestion } from '../api/basicQuiz';
import { FreeCourseError } from '../api/freeCourses';
import {
  dimensionNames, practiceDimensions, practiceModes, practiceOverview, practicePath, practiceSettings,
  readExercise, sendPractice, type Dimension, type Exercise, type PracticeCommand,
  type PracticeCourse, type PracticeMode,
} from '../api/personalizedPractice';

const props = defineProps<{
  owner: string;
  embedded?: boolean;
  initialScope?: { course_id: string; course_version: string; topic_id: string };
}>();
const emit = defineEmits<{ saved: [] }>();
const inputId = useId();
const modeOptions = ['smart','weak','challenge'] as const;
const modeCards = {
  smart: { title:practiceModes.smart, description:'从当前课程选择合适的练习', icon:'✧' },
  weak: { title:'薄弱点强化', description:'围绕已有作答中的薄弱点练习', icon:'◎' },
  challenge: { title:'进阶挑战', description:'在更复杂的条件下应用本课知识', icon:'↗' },
  custom: { title:practiceModes.custom, description:'按四维偏好选择一道题', icon:'≡' },
};
const customDialog = ref<HTMLDialogElement>();
const customLauncher = ref<HTMLButtonElement>();
const customPreferences = ref<Partial<Record<Dimension, string>>>({});
const opened = ref(false);
const overview = shallowRef<Awaited<ReturnType<typeof practiceOverview>>>();
const selected = ref('');
const settings = shallowRef<Awaited<ReturnType<typeof practiceSettings>>>();
const state = shallowRef<Exercise>();
const mode = ref<PracticeMode>('smart');
const topic = ref('');
const preferences = ref<Partial<Record<Dimension, string>>>({});
const answer = ref<QuizAnswer['value']>('');
const busy = ref(false);
const issue = ref('');
const confirmBasics = ref(false);
const bookmarked = ref(false);
const stage = ref<HTMLElement>();
const pending = shallowRef<{ operation: string; command: PracticeCommand }>();
let task = new AbortController();
let timer: ReturnType<typeof setTimeout> | undefined;

const course = computed(() => overview.value?.courses.find(row => row.course_id === selected.value));
const topicName = computed(() => settings.value?.topics.find(item => item.id === topic.value)?.name);
const availableMode = computed(() => settings.value?.available_modes.includes(mode.value));
const canAnswer = computed(() => typeof answer.value === 'string' ? Boolean(answer.value.trim()) : Boolean(answer.value.length));
const results = { correct: '正确', incorrect: '错误', self: '自评', blank: '未作答' };
const dates = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' });

function cancel() {
  clearTimeout(timer);
  task.abort();
  task = new AbortController();
}

function timeout(context: AbortController) {
  return AbortSignal.any([context.signal, AbortSignal.timeout(15000)]);
}

function clearSelection() {
  cancel();
  settings.value = undefined;
  state.value = undefined;
  pending.value = undefined;
  issue.value = '';
  busy.value = false;
  topic.value = '';
  preferences.value = {};
  answer.value = '';
  confirmBasics.value = false;
  bookmarked.value = false;
}

function handleError(error: unknown) {
  if ((error instanceof FreeCourseError || error instanceof SessionError) && [401, 403, 404].includes(error.status)) {
    cancel();
    state.value = undefined;
    settings.value = undefined;
    pending.value = undefined;
    overview.value = undefined;
    selected.value = '';
    busy.value = false;
    issue.value = '当前账号或课程访问已变更，请重新读取。';
    return;
  }
  issue.value = '暂时无法读取，请重试。';
}

function setState(value: Exercise | undefined) {
  const previous = state.value;
  state.value = value;
  clearTimeout(timer);
  if (value?.state === 'ready' && (previous?.state !== 'ready' || previous.exercise_id !== value.exercise_id)) {
    answer.value = 'options' in value.question ? [] : '';
    void nextTick(() => stage.value?.focus());
  }
  if (value?.state === 'submitted' && (previous?.state !== 'submitted' || previous.exercise_id !== value.exercise_id)) void nextTick(() => stage.value?.focus());
  if (value?.state === 'running') timer = setTimeout(() => void refresh(), 1200);
}

async function loadOverview(context = task) {
  try {
    const data = await practiceOverview(timeout(context));
    if (!context.signal.aborted) overview.value = data;
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  }
}

async function loadCourse(value: PracticeCourse, context = task) {
  const result = await practiceSettings(value, timeout(context));
  if (!context.signal.aborted) {
    settings.value = result;
    setState(result.active ?? undefined);
  }
}

watch(selected, async () => {
  if (!selected.value && !overview.value) return;
  clearSelection();
  if (!course.value) return;
  const context = task;
  try {
    await loadCourse(course.value, context);
    const scope = props.initialScope;
    if (!context.signal.aborted && scope && scope.course_id === course.value?.course_id
      && scope.course_version === course.value?.course_version) {
      if (settings.value?.topics.some(item => item.id === scope.topic_id)) topic.value = scope.topic_id;
      else {
        settings.value = undefined;
        issue.value = '该知识点的练习入口已失效。';
      }
    }
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  }
});
watch([topic, mode], () => { confirmBasics.value = false; });

async function refresh() {
  if (!course.value || !state.value || busy.value) return;
  const context = task;
  issue.value = '';
  try {
    const value = await readExercise(course.value.course_id, state.value.exercise_id, timeout(context));
    if (!context.signal.aborted) {
      setState(value);
      if (value.state === 'submitted' && pending.value?.operation === 'answer') {
        pending.value = undefined;
        emit('saved');
        await loadOverview(context);
      }
    }
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  }
}

async function run(operation: string, path: string, data: object) {
  if (busy.value || !course.value) return;
  const context = task;
  const current = course.value;
  const previousId = state.value?.exercise_id;
  const request = pending.value ?? { operation, command: { path, data, key: crypto.randomUUID() } };
  if (request.operation !== operation) return;
  confirmBasics.value = false;
  issue.value = '';
  busy.value = true;
  pending.value = request;
  try {
    const returnedId = await sendPractice(props.owner, request.command, timeout(context));
    if (context.signal.aborted) return;
    if (operation === 'bookmark') bookmarked.value = true;
    const exerciseId = returnedId ?? previousId;
    if (exerciseId && operation !== 'bookmark') {
      const value = await readExercise(current.course_id, exerciseId, timeout(context));
      if (context.signal.aborted) return;
      setState(value);
    }
    pending.value = undefined;
    if (operation === 'answer' || operation === 'bookmark') {
      emit('saved');
      await loadOverview(context);
    }
  } catch (error) {
    if (context.signal.aborted) return;
    if (error instanceof FreeCourseError && error.status < 500) {
      pending.value = undefined;
      if ([401, 403, 404].includes(error.status)) {
        handleError(error);
      } else if (error.code === 'UNKNOWN_DISPATCH' && operation === 'continue' && state.value) {
        setState({ ...state.value, state: 'unknown' });
      } else if (error.status === 409) {
        try {
          await loadCourse(current, context);
          if (context.signal.aborted) return;
          if (operation === 'start' && mode.value === 'weak' && !state.value
            && error.code === 'NOT_READY' && !('accept_course_basics' in request.command.data)) {
            confirmBasics.value = true;
          } else if (!state.value && previousId) {
            const value = await readExercise(current.course_id, previousId, timeout(context));
            if (!context.signal.aborted) setState(value);
          } else if (!state.value) {
            issue.value = '当前无法执行该操作，请重新读取课程或稍后再试。';
          }
        } catch (failure) {
          if (!context.signal.aborted) handleError(failure);
        }
      } else {
        issue.value = '本次操作未被接受，请检查后重试。';
      }
    } else if (operation === 'start' || operation === 'continue') {
      issue.value = '生成结果待核实，请重新读取进度。';
    } else {
      issue.value = '操作结果尚未确认，可用同一次请求重试。';
    }
  } finally {
    if (!context.signal.aborted) busy.value = false;
  }
}

function openCustom() {
  if (!settings.value?.available_modes.includes('custom') || busy.value || pending.value) return;
  customPreferences.value = { ...preferences.value };
  const dialog = customDialog.value;
  if (dialog?.showModal) dialog.showModal();
  else dialog?.setAttribute('open','');
}

function setCustomPreference(field: Dimension, value: string) {
  if (value) customPreferences.value[field] = value;
  else delete customPreferences.value[field];
}

function closeCustom(confirmed = false) {
  const dialog = customDialog.value;
  if (!dialog?.open) return;
  if (dialog.close) dialog.close();
  else dialog.removeAttribute('open');
  customLauncher.value?.focus({ preventScroll:true });
  if (confirmed && course.value && settings.value?.generation_available) {
    mode.value = 'custom';
    preferences.value = customPreferences.value;
    start();
  }
}

function start(fallback = false) {
  if (!course.value || !settings.value?.generation_available || !availableMode.value) return;
  void run('start', practicePath(course.value.course_id), {
    course_version: course.value.course_version, mode: mode.value, topic_id: topic.value || null,
    ...(mode.value === 'custom' && { preferences: preferences.value }),
    ...(fallback && { accept_course_basics: true }),
  });
}

async function verifyGeneration() {
  if (!course.value || busy.value || !pending.value) return;
  const context = task;
  busy.value = true;
  try {
    const current = course.value;
    if (pending.value.operation === 'continue' && state.value) {
      const latest = await readExercise(current.course_id, state.value.exercise_id, timeout(context));
      if (context.signal.aborted) return;
      setState(latest);
    } else {
      await loadCourse(current, context);
      if (context.signal.aborted) return;
    }
    issue.value = '';
    pending.value = undefined;
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  } finally {
    if (!context.signal.aborted) busy.value = false;
  }
}

function update(operation: 'answer' | 'continue' | 'abandon' | 'bookmark') {
  const item = state.value;
  if (!item || !course.value) return;
  const data = { course_version: item.course_version, generation: item.generation };
  const path = practicePath(course.value.course_id, item.exercise_id) + '/' + operation;
  if (operation === 'answer' && item.state === 'ready' && canAnswer.value) {
    void run(operation, path, { ...data, answer: {
      question_id: item.question.id, version: item.question.version, value: answer.value,
    } });
  } else if (operation !== 'answer') {
    void run(operation, path, data);
  }
}

async function reopen(entry: NonNullable<typeof overview.value>['recent'][number]) {
  if (busy.value) return;
  const current = overview.value?.courses.find(item => item.course_id === entry.course_id);
  if (!current) return;
  selected.value = current.course_id;
  await nextTick();
  clearSelection();
  const context = task;
  issue.value = '';
  busy.value = true;
  try {
    const saved = await readExercise(current.course_id, entry.exercise_id, timeout(context));
    if (!context.signal.aborted) setState(saved);
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  } finally {
    if (!context.signal.aborted) busy.value = false;
  }
}

async function nextPractice() {
  if (!course.value || busy.value) return;
  const current = course.value;
  clearSelection();
  const context = task;
  try {
    await loadCourse(current, context);
  } catch (error) {
    if (!context.signal.aborted) handleError(error);
  }
}

function choose(option: string, multiple: boolean, checked: boolean) {
  const current = Array.isArray(answer.value) ? answer.value : [];
  answer.value = multiple ? checked ? [...current, option] : current.filter(id => id !== option) : [option];
}

function display(question: QuizQuestion, value: QuizAnswer['value'] | null) {
  if (typeof value === 'string') return value;
  if (Array.isArray(value) && 'options' in question) {
    return question.options.filter(option => value.includes(option.id)).map(option => option.label).join('、');
  }
  return '未作答';
}

async function open() {
  opened.value = true;
  const context = task;
  await loadOverview(context);
  if (context.signal.aborted || !props.initialScope) return;
  const scope = props.initialScope;
  if (overview.value?.courses.some(item => item.course_id === scope.course_id
    && item.course_version === scope.course_version)) {
    selected.value = scope.course_id;
  } else if (overview.value) {
    issue.value = '该课程的专项练习入口已失效。';
  }
}

if (props.initialScope || props.embedded) void open();

onBeforeUnmount(cancel);
</script>

<template>
  <section
    class="personalized-practice"
    :class="{ surface: !embedded }"
    :aria-labelledby="embedded ? undefined : inputId + '-title'"
    :aria-label="embedded ? '个性化练习' : undefined"
  >
    <header v-if="!embedded">
      <h2 :id="inputId + '-title'">
        个性化练习
      </h2>
      <button
        v-if="!opened"
        type="button"
        @click="open"
      >
        开始练习
      </button>
    </header>
    <template v-if="opened">
      <p
        v-if="issue"
        role="status"
      >
        {{ issue }}
      </p>
      <button
        v-if="pending && !busy && ['start', 'continue'].includes(pending.operation)"
        type="button"
        @click="verifyGeneration"
      >
        重新读取进度
      </button>
      <button
        v-else-if="pending && !busy"
        type="button"
        @click="run(pending.operation, pending.command.path, pending.command.data)"
      >
        重试本次操作
      </button>
      <button
        v-else-if="issue && !overview"
        type="button"
        @click="loadOverview()"
      >
        重新读取
      </button>
      <p
        v-else-if="!overview"
        role="status"
      >
        正在读取可练习课程…
      </p>
      <p v-else-if="!overview.courses.length">
        完成一门课堂后即可练习。
      </p>
      <template v-else>
        <div
          class="practice-scope"
          :class="{ surface: embedded }"
        >
          <label class="practice-field">练习课程
            <select
              v-model="selected"
              :disabled="busy"
            >
              <option value="">选择课程</option>
              <option
                v-for="item in overview.courses"
                :key="item.course_id"
                :value="item.course_id"
              >{{ item.title }}</option>
            </select>
          </label>
          <label
            v-if="settings && (!state || state.state === 'abandoned')"
            class="practice-field"
          >练习知识点（选填）
            <select
              v-model="topic"
              :disabled="!settings.topics.length || busy || Boolean(pending)"
            >
              <option value="">{{ settings.topics.length ? '不限知识点' : '按课堂材料选题' }}</option>
              <option
                v-for="item in settings.topics"
                :key="item.id"
                :value="item.id"
              >{{ item.name }}</option>
            </select>
          </label>
        </div>
        <form
          v-if="settings && (!state || state.state === 'abandoned')"
          @submit.prevent="mode === 'custom' ? openCustom() : start()"
        >
          <fieldset
            class="mode-grid"
            :disabled="busy || Boolean(pending)"
          >
            <legend class="mode-legend">
              练习方式
            </legend>
            <label
              v-for="choice in modeOptions"
              :key="choice"
              class="surface mode-card"
            >
              <input
                v-model="mode"
                type="radio"
                :name="inputId + '-mode'"
                :value="choice"
                :disabled="!settings.available_modes.includes(choice)"
              >
              <span
                class="mode-icon"
                aria-hidden="true"
              >{{ modeCards[choice].icon }}</span>
              <span><strong>{{ modeCards[choice].title }}</strong><small>{{ modeCards[choice].description }}</small></span>
            </label>
            <button
              ref="customLauncher"
              class="surface mode-card"
              type="button"
              :disabled="!settings.available_modes.includes('custom')"
              :aria-pressed="mode === 'custom'"
              aria-haspopup="dialog"
              @click="openCustom"
            >
              <span
                class="mode-icon"
                aria-hidden="true"
              >{{ modeCards.custom.icon }}</span>
              <span><strong>{{ modeCards.custom.title }}</strong><small>{{ modeCards.custom.description }}</small></span>
            </button>
          </fieldset>
          <dialog
            ref="customDialog"
            class="practice-custom"
            :aria-labelledby="inputId + '-custom-title'"
            @cancel.prevent="closeCustom()"
            @click.self="closeCustom()"
          >
            <div class="practice-custom-body">
              <h3 :id="inputId + '-custom-title'">
                自定义练习
              </h3>
              <p>{{ course?.title }} · {{ topicName || '不限知识点' }}</p>
              <fieldset class="practice-dimensions">
                <legend>出题偏好（选填）</legend>
                <label
                  v-for="(choices, field) in practiceDimensions"
                  :key="field"
                  class="practice-field"
                >
                  {{ dimensionNames[field] }}
                  <select
                    :value="customPreferences[field] ?? ''"
                    @change="setCustomPreference(field, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">不限</option>
                    <option
                      v-for="choice in choices"
                      :key="choice"
                      :value="choice"
                    >{{ choice }}</option>
                  </select>
                </label>
              </fieldset>
              <footer>
                <button
                  class="secondary"
                  type="button"
                  @click="closeCustom()"
                >
                  取消
                </button>
                <button
                  class="primary"
                  type="button"
                  :disabled="!settings.generation_available"
                  @click="closeCustom(true)"
                >
                  生成一道题
                </button>
              </footer>
            </div>
          </dialog>
          <p v-if="!settings.generation_available">
            本课暂时无法生成练习。
          </p>
          <p
            v-if="confirmBasics"
            role="status"
          >
            当前范围缺少可核实的薄弱点记录。可以按本课基础目标练习。
          </p>
          <button
            v-if="confirmBasics"
            type="button"
            :disabled="busy"
            @click="start(true)"
          >
            从本课基础开始
          </button>
          <button
            v-else-if="mode !== 'custom'"
            class="primary"
            type="submit"
            :disabled="busy || Boolean(pending) || !settings.generation_available || !availableMode"
          >
            生成一道题
          </button>
        </form>
        <p
          v-else-if="state?.state === 'running'"
          role="status"
        >
          正在生成并审核题目…{{ state.auto_recovering ? automaticHint : '' }}
        </p>
        <template v-else-if="state?.state === 'unknown'">
          <p role="status">
            生成结果待核实，可稍后查看。
          </p>
          <button
            type="button"
            @click="refresh"
          >
            查看进度
          </button>
        </template>
        <template v-else-if="state?.state === 'failed' && pending?.operation !== 'continue'">
          <p role="status">
            {{ state.retryable ? '暂未生成可用题目，可以继续本次练习。' : '本次练习暂时无法继续。' }}
          </p>
          <button
            v-if="state.retryable"
            type="button"
            :disabled="busy || Boolean(pending)"
            @click="update('continue')"
          >
            继续生成
          </button>
          <button
            type="button"
            :disabled="busy || Boolean(pending)"
            @click="update('abandon')"
          >
            结束本次练习
          </button>
        </template>
        <form
          v-else-if="state?.state === 'ready'"
          @submit.prevent="update('answer')"
        >
          <h3
            ref="stage"
            tabindex="-1"
          >
            {{ state.question.prompt }}
          </h3>
          <fieldset :disabled="busy || Boolean(pending)">
            <legend>本次作答</legend>
            <template v-if="'options' in state.question">
              <label
                v-for="option in state.question.options"
                :key="option.id"
              >
                <input
                  :type="state.question.kind === 'multiple' ? 'checkbox' : 'radio'"
                  :name="inputId + '-answer'"
                  :checked="Array.isArray(answer) && answer.includes(option.id)"
                  @change="choose(option.id, state.question.kind === 'multiple', ($event.target as HTMLInputElement).checked)"
                >
                {{ option.label }}
              </label>
            </template>
            <textarea
              v-else
              v-model="answer"
              aria-label="本次作答"
              rows="4"
              maxlength="4000"
            />
          </fieldset>
          <button
            type="submit"
            :disabled="busy || Boolean(pending) || !canAnswer"
          >
            提交答案
          </button>
          <button
            type="button"
            :disabled="busy || Boolean(pending)"
            @click="update('abandon')"
          >
            结束本次练习
          </button>
        </form>
        <div
          v-else-if="state?.state === 'submitted'"
          class="practice-feedback"
        >
          <h3
            ref="stage"
            tabindex="-1"
          >
            练习反馈 · {{ results[state.feedback.result] }}
          </h3>
          <p>{{ state.feedback.question.prompt }}</p>
          <dl>
            <div><dt>你的答案</dt><dd>{{ display(state.feedback.question, state.feedback.response) }}</dd></div>
            <div><dt>参考答案</dt><dd>{{ display(state.feedback.question, state.feedback.reference) }}</dd></div>
            <div><dt>解析</dt><dd>{{ state.feedback.explanation }}</dd></div>
            <div
              v-for="(label, field) in dimensionNames"
              :key="field"
            >
              <dt>{{ label }}</dt><dd>{{ state.feedback.dimensions[field] }}{{ state.differences.includes(field) ? '（与偏好不同）' : '' }}</dd>
            </div>
          </dl>
          <CourseMasterySummary
            v-if="course"
            :course="course.course_id"
            :owner="owner"
            :version="state.course_version"
            :revision="state.exercise_id"
          />
          <p v-if="state.feedback.result === 'incorrect'">
            已收录到错题本。
          </p>
          <button
            v-if="state.feedback.result === 'self'"
            type="button"
            :disabled="busy || bookmarked || Boolean(pending) || state.course_version !== course?.course_version"
            @click="update('bookmark')"
          >
            {{ bookmarked ? '已收藏' : '收藏到错题本' }}
          </button>
          <button
            type="button"
            :disabled="busy"
            @click="nextPractice"
          >
            返回选题
          </button>
        </div>
        <button
          v-if="issue && state?.state === 'running'"
          type="button"
          @click="refresh"
        >
          重新查看进度
        </button>
        <button
          v-if="issue && course && !settings && !state && !pending"
          type="button"
          @click="nextPractice"
        >
          重新读取课程
        </button>
      </template>
      <div
        v-if="overview"
        class="practice-recent"
        :class="{ surface: embedded }"
      >
        <h3>最近练习</h3>
        <p v-if="!overview.recent.length">
          完成一道个性化练习后，可在这里回看解析。
        </p>
        <ul v-else>
          <li
            v-for="entry in overview.recent"
            :key="entry.exercise_id"
          >
            <div class="recent-title">
              <strong>{{ entry.topic_name || '课堂知识' }}</strong>
              <small>{{ overview.courses.find(item => item.course_id === entry.course_id)?.title }}
                · {{ modeCards[entry.mode].title }} · {{ dates.format(new Date(entry.submitted_at)) }}</small>
            </div>
            <span class="recent-result">{{ results[entry.result] }}</span>
            <button
              type="button"
              :disabled="busy"
              @click="reopen(entry)"
            >
              查看解析
            </button>
          </li>
        </ul>
      </div>
    </template>
  </section>
</template>

<style scoped>
.personalized-practice { margin:0 0 20px; }
.personalized-practice.surface { padding:16px; }
.practice-scope,.practice-dimensions { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px 14px; }
.practice-scope { padding:14px 16px; }
.practice-scope .practice-field,.practice-dimensions .practice-field { max-width:none; margin:0; }
.practice-field select { min-width:0; width:100%; }
.mode-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; border:0; padding:0; }
.mode-legend { margin-bottom:8px; }
.mode-card { display:flex; align-items:center; gap:8px; padding:12px; min-width:0; min-height:66px; text-align:left; color:var(--ink); }
.mode-card:hover,.mode-card:has(input:checked),.mode-card[aria-pressed=true] { border-color:#bac6f4; background:#f2f4ff; }
.mode-card:has(input:disabled) { opacity:.65; }
.mode-card input { min-width:13px; accent-color:var(--accent); }
.mode-card small,.recent-title small { display:block; color:var(--muted); }
.mode-icon { flex:none; display:grid; place-items:center; width:28px; height:28px; border-radius:8px; background:var(--accent-soft); color:var(--accent); }
.practice-custom { padding:0; width:min(560px,calc(100% - 30px)); max-height:calc(100dvh - 30px); border:1px solid var(--line); border-radius:14px; color:var(--ink); }
.practice-custom::backdrop { background:#17253a66; }
.practice-custom-body { padding:18px; }
.practice-custom footer { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:8px; }
.practice-custom p,.practice-recent > p { color:var(--muted); }
.practice-recent li { display:flex; flex-wrap:wrap; align-items:center; gap:6px 14px; padding-block:8px; border-top:1px solid var(--line); }
.recent-title { flex:1 1 125px; }
.recent-result { color:var(--muted); font-size:13px; }
@media (max-width:620px) {
  .mode-grid { grid-template-columns:minmax(0,1fr); }
  .practice-scope { grid-template-columns:minmax(0,1fr); }
}
header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; }
h2, h3 { margin: 0; }
form, .practice-feedback, .practice-recent { margin-top: 16px; }
fieldset { display: flex; flex-wrap: wrap; gap: 8px 16px; border: 1px solid var(--line); margin: 0 0 12px; padding: 10px; min-width: 0; }
legend, dt { font-weight: 600; }
.practice-field { display: grid; gap: 4px; max-width: 26rem; margin: 8px 0; }
select, button, textarea { color: var(--ink); font: inherit; border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; background: var(--surface); min-height: 40px; }
button { cursor: pointer; }
button:disabled { cursor: default; opacity: .65; }
button + button { margin-inline-start: 8px; }
textarea { width: 100%; resize: vertical; }
dd { margin: 0 0 8px; }
ul { display: grid; gap: 6px; padding: 0; list-style: none; }
li button { text-align: start; }
</style>
