<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useId } from 'vue';
import { SessionError } from '../api/auth';
import { visibleOptions } from '../lessons/quizPresentation';
import type { QuizAnswer } from '../api/basicQuiz';
import {
  MistakesReadError, readMistakeHistory, readMistakeRedo, writeMistake,
  type MistakeAction, type MistakeEntry, type MistakeHistory, type MistakeRedo, type MixedMistake,
} from '../api/mistakes';

const props = defineProps<{ entry: MixedMistake; owner: string }>();
const emit = defineEmits<{ updated: [entry: MixedMistake]; revoked: [] }>();
const slots = defineSlots<{ variant?(props: { entry: MistakeEntry }): unknown }>();
const history = shallowRef<MistakeHistory>();
const redo = shallowRef<MistakeRedo>();
const answer = ref<QuizAnswer['value']>('');
const showingHistory = ref(false);
const busy = ref(false);
const message = ref('');
const stale = ref(false);
const needsRefresh = ref(false);
const pending = shallowRef<{ action: MistakeAction; key: string }>();
const stage = ref<HTMLElement>();
const id = useId();
const controller = new AbortController();
const latest = computed(() => history.value?.attempts.at(-1));
const canSubmit = computed(() => !!(typeof answer.value === 'string' ? answer.value.trim() : answer.value.length));
const resultNames = { correct: '正确', incorrect: '错误', self: '待自评', blank: '未答' };
const attemptNames = { after_class: '课后测验', variant: '相似题练习', personalized: '个性化练习', redo: '重新作答' };
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });

function signal() {
  return AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
}

function display(attempt: MistakeHistory['attempts'][number], value: QuizAnswer['value'] | null) {
  if (!value) return '未作答';
  if (typeof value === 'string') return value;
  return 'options' in attempt.question
    ? attempt.question.options.filter(option => value.includes(option.id)).map(option => option.label).join('、')
    : '';
}

async function focusStage() {
  await nextTick();
  stage.value?.focus();
}

function revoke(failure: unknown) {
  if ((failure instanceof MistakesReadError || failure instanceof SessionError)
    && [401, 403, 404].includes(failure.status)) {
    history.value = undefined;
    redo.value = undefined;
    pending.value = undefined;
    emit('revoked');
    return true;
  }
  return false;
}

function accept(value: MistakeHistory) {
  if (history.value && history.value.entry.revision > value.entry.revision) return;
  history.value = value;
  emit('updated', value.entry);
}

async function readHistory() {
  try {
    const result = await readMistakeHistory(props.entry, signal());
    if (!controller.signal.aborted && (!history.value || result.entry.revision >= history.value.entry.revision)) {
      needsRefresh.value = false;
      accept(result);
    }
  } catch (error) {
    if (!controller.signal.aborted && !revoke(error)) message.value = '历史记录暂时无法读取，请重试。';
  }
}

async function load() {
  if (busy.value) return;
  busy.value = true;
  message.value = '';
  try {
    await readHistory();
  } finally {
    busy.value = false;
  }
}

async function beginRedo() {
  if (!history.value || busy.value || pending.value || needsRefresh.value) return;
  busy.value = true;
  message.value = '';
  try {
    const result = await readMistakeRedo(history.value, signal());
    if (controller.signal.aborted) return;
    answer.value = 'options' in result.question ? [] : '';
    showingHistory.value = false;
    redo.value = result;
    await focusStage();
  } catch (error) {
    if (!controller.signal.aborted && !revoke(error)) {
      message.value = '暂时无法读取重做题目，请重试。';
      if (error instanceof MistakesReadError && error.code === 'STALE_VERSION') {
        stale.value = true;
        message.value = '课程版本已更新，这条历史仍可查看。';
      }
    }
  } finally {
    busy.value = false;
  }
}

async function returnToReview() {
  if (busy.value) return;
  const needsRead = Boolean(pending.value);
  pending.value = undefined;
  redo.value = undefined;
  message.value = '';
  if (needsRead) await load();
  await focusStage();
}

function choose(option: string, multiple: boolean, checked: boolean) {
  if (!multiple) {
    answer.value = [option];
    return;
  }
  const previous = Array.isArray(answer.value) ? answer.value : [];
  answer.value = checked ? [...previous, option] : previous.filter(value => value !== option);
}

async function send(action?: MistakeAction) {
  if (!history.value || busy.value || stale.value || needsRefresh.value || (!action && !pending.value)) return;
  pending.value ??= { action: action!, key: crypto.randomUUID() };
  const command = pending.value;
  busy.value = true;
  message.value = '';
  try {
    const result = await writeMistake(history.value.entry, command.action, props.owner, command.key, signal());
    if (controller.signal.aborted) return;
    pending.value = undefined;
    if (result.kind === 'redo') {
      accept(result.history);
      redo.value = undefined;
      await focusStage();
    } else {
      accept({ ...history.value, entry: result.entry });
      message.value = history.value.entry.revision > result.entry.revision
        ? '已确认本次操作，当前展示最新记录。'
        : result.entry.consolidated ? '已标记巩固。' : '已移回待巩固。';
    }
  } catch (error) {
    if (controller.signal.aborted || revoke(error)) return;
    if (error instanceof MistakesReadError && error.status < 500) {
      pending.value = undefined;
      if (error.status === 409) {
        stale.value = error.code === 'STALE_VERSION';
        needsRefresh.value = true;
        redo.value = undefined;
        await readHistory();
        if (history.value && !message.value) {
          message.value = stale.value ? '课程版本已更新，这条历史仍可查看。' : '记录已更新，请查看后再操作。';
        }
        await focusStage();
      } else {
        message.value = '本次操作未被接受，请检查后重试。';
      }
      return;
    }
    await readHistory();
    if (pending.value) message.value = '操作结果尚未确认，可重试本次操作。';
  } finally {
    busy.value = false;
  }
}

function submitRedo() {
  if (redo.value && canSubmit.value) {
    void send({ kind: 'redo', revision: redo.value.revision, question: redo.value.question, value: answer.value });
  }
}

onMounted(load);
onBeforeUnmount(() => controller.abort());
</script>

<template>
  <div class="mistake-detail">
    <p
      v-if="message"
      role="status"
    >
      {{ message }}
    </p>
    <template v-if="redo">
      <form @submit.prevent="submitRedo">
        <h3
          ref="stage"
          tabindex="-1"
        >
          重新作答
        </h3>
        <fieldset :disabled="busy || !!pending">
          <legend>{{ redo.question.prompt }}</legend>
          <template v-if="'options' in redo.question">
            <label
              v-for="option in visibleOptions(redo.question.options)"
              :key="option.id"
              class="mistake-answer"
            >
              <input
                :type="redo.question.kind === 'multiple' ? 'checkbox' : 'radio'"
                :name="id"
                :checked="answer.includes(option.id)"
                @change="choose(option.id, redo.question.kind === 'multiple', ($event.target as HTMLInputElement).checked)"
              >
              <span class="option-letter">{{ option.letter }}</span>
              <span>{{ option.label }}</span>
            </label>
          </template>
          <label v-else>
            <span>本次作答</span>
            <textarea
              v-if="redo.question.kind === 'essay'"
              v-model="answer"
              rows="4"
              maxlength="4000"
            />
            <input
              v-else
              v-model="answer"
              type="text"
              maxlength="4000"
            >
          </label>
        </fieldset>
        <div class="action-row">
          <button
            v-if="pending"
            class="primary"
            type="button"
            :disabled="busy"
            @click="send()"
          >
            重试本次提交
          </button>
          <button
            v-else
            class="primary"
            type="submit"
            :disabled="busy || !canSubmit"
          >
            提交
          </button>
          <button
            class="secondary"
            type="button"
            :disabled="busy"
            @click="returnToReview"
          >
            返回复盘
          </button>
        </div>
      </form>
    </template>
    <template v-else-if="history && latest">
      <h3
        ref="stage"
        tabindex="-1"
      >
        作答复盘
      </h3>
      <dl class="mistake-explanation answer-summary">
        <div>
          <dt>上次作答 <span class="answer-result" :class="'result-' + latest.result">{{ resultNames[latest.result] }}</span></dt>
          <dd>{{ display(latest, latest.response) }}</dd>
        </div>
        <div>
          <dt>{{ latest.result === 'self' ? '参考答案' : '正确答案' }}</dt>
          <dd>{{ display(latest, latest.reference) }}</dd>
        </div>
      </dl>
      <ul v-if="'options' in latest.question" class="review-options" aria-label="原题选项">
        <li
          v-for="option in visibleOptions(latest.question.options)"
          :key="option.id"
          class="mistake-answer"
        >
          <span class="option-letter">{{ option.letter }}</span>
          <span class="option-copy">{{ option.label }}</span>
          <span
            v-if="Array.isArray(latest.response) && latest.response.includes(option.id)"
            class="answer-tag"
          >我的选择</span>
          <span v-if="Array.isArray(latest.reference) && latest.reference.includes(option.id)" class="answer-tag reference-tag">正确选项</span>
        </li>
      </ul>
      <dl class="mistake-explanation answer-analysis">
        <dt>{{ latest.result === 'self' ? '自评说明' : '答案解析' }}</dt>
        <dd>{{ latest.explanation }}</dd>
      </dl>
      <div class="action-row">
        <button
          v-if="needsRefresh"
          class="secondary"
          type="button"
          :disabled="busy"
          @click="load"
        >
          重新读取
        </button>
        <button
          v-if="!stale"
          class="secondary"
          type="button"
          :disabled="busy || !!pending || needsRefresh"
          @click="beginRedo"
        >
          重新作答
        </button>
        <button
          class="secondary"
          type="button"
          :aria-expanded="showingHistory"
          :aria-controls="id + '-history'"
          @click="showingHistory = !showingHistory"
        >
          历次记录
        </button>
        <button
          v-if="pending"
          class="secondary"
          type="button"
          :disabled="busy"
          @click="send()"
        >
          重试本次标记
        </button>
        <button
          v-else-if="!stale"
          class="secondary"
          type="button"
          :disabled="busy || needsRefresh"
          @click="send({ kind: 'mark', revision: history.entry.revision, consolidated: !history.entry.consolidated })"
        >
          {{ history.entry.consolidated ? '撤销已巩固' : '标记已巩固' }}
        </button>
      </div>
      <slot
        v-if="slots.variant && !stale && history.entry.origin === 'original' && history.attempts[0]!.result === 'incorrect' && !pending && !needsRefresh"
        name="variant"
        :entry="history.entry"
      />
      <ol
        v-if="showingHistory"
        :id="id + '-history'"
        class="mistake-history"
      >
        <li
          v-for="(attempt, index) in history.attempts"
          :key="index"
        >
          <p>
            {{ attemptNames[attempt.source] }} · {{ resultNames[attempt.result] }} ·
            <time :datetime="attempt.at">{{ dateFormat.format(new Date(attempt.at)) }}</time>
          </p>
          <dl class="mistake-explanation">
            <dt>作答</dt>
            <dd>{{ display(attempt, attempt.response) }}</dd>
            <dt>{{ attempt.result === 'self' ? '参考答案' : '正确答案' }}</dt>
            <dd>{{ display(attempt, attempt.reference) }}</dd>
            <dt>{{ attempt.result === 'self' ? '自评说明' : '答案解析' }}</dt>
            <dd>{{ attempt.explanation }}</dd>
          </dl>
        </li>
      </ol>
    </template>
    <p
      v-else-if="busy"
      role="status"
    >
      正在读取历史记录。
    </p>
    <button
      v-else
      class="secondary"
      type="button"
      @click="load"
    >
      重新读取
    </button>
  </div>
</template>

<style scoped>
.mistake-detail { padding:14px clamp(12px,2vw,20px) 16px; border:1px solid var(--line); border-radius:10px; background:#fff; }
.mistake-detail > .action-row { margin:12px 0 8px; }
.mistake-detail h3 { margin: 0; font-size: 16px; }
.mistake-explanation { margin: 8px 0; }
.mistake-explanation dt { color: var(--muted); font-weight: 600; }
.mistake-explanation dd { margin: 0 0 8px; white-space: pre-wrap; }
.mistake-detail fieldset { border: 0; margin: 10px 0; padding: 0; min-width: 0; }
.mistake-detail legend { padding: 0; margin-bottom: 8px; }
.answer-summary { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr)); gap:8px; }
.answer-summary > div,.answer-analysis { padding:10px 12px; border-radius:8px; background:var(--canvas); }
.answer-summary dd,.answer-analysis dd { margin-bottom:0; }
.answer-result,.answer-tag { display:inline-block; margin-inline-start:4px; padding:1px 6px; background:var(--accent-soft); color:var(--accent); border-radius:5px; font-size:12px; }
.result-incorrect { background:#f9e9e6; color:#a53435; }
.result-correct,.reference-tag { background:#e2f2eb; color:#176447; }
.review-options { list-style:none; padding:0; }
.mistake-answer { display:flex; flex-wrap:wrap; align-items:center; gap:5px 9px; min-height:42px; margin-bottom:6px; padding:8px 10px; border:1px solid var(--line); border-radius:7px; }
.mistake-answer:has(input:checked) { border-color:#bac6f4; background:#f2f4ff; }
.mistake-answer input { accent-color:var(--accent); }
.option-letter { min-width:18px; color:var(--muted); font-weight:650; }
.option-copy { flex:1 1 90px; overflow-wrap:anywhere; white-space:pre-wrap; }
.mistake-detail textarea, .mistake-detail input[type="text"] {
  display: block; width: 100%; margin-top: 4px; padding: 8px; border: 1px solid var(--line);
  border-radius: 6px; color: var(--ink); background: var(--surface);
}
.mistake-history { list-style:none; display:grid; gap:8px; margin:12px 0 0; padding:12px 0 0; border-top:1px solid var(--line); }
.mistake-history > li { padding:6px 12px; background:var(--canvas); border-radius:8px; }
</style>
