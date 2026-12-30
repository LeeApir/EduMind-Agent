<script setup lang="ts">
import { computed, inject, onBeforeUnmount, onMounted, ref, useId } from 'vue';
import { routerKey } from 'vue-router';
import type { ReadyQuiz, SubmittedQuiz } from '../api/basicQuiz';
import { useBasicQuizDraft, type DraftAccessFailure } from '../lessons/basicQuizDraft';
import { useBasicQuizSubmission } from '../lessons/basicQuizSubmission';
import type { FollowupSource } from '../api/quizFollowup';
import { visibleOptions } from '../lessons/quizPresentation';
import QuizReview from './QuizReview.vue';
import QuizAnswerCard from './QuizAnswerCard.vue';

const props = defineProps<{ quiz: ReadyQuiz; course: string; owner: string }>();
defineSlots<{ bookmark?(props: { source: FollowupSource }): unknown }>();
const emit = defineEmits<{ invalid: [reason: DraftAccessFailure]; recap: [review: SubmittedQuiz] }>();
const { draft, state, dirty, unsaved, flush, resolveConflict, revision } = useBasicQuizDraft(
  props.course, props.owner, props.quiz, reason => emit('invalid', reason));
const { review, busy, feedback, frozen, command, submit } = useBasicQuizSubmission(
  props.course, props.owner, props.quiz, flush, () => revision.value, reason => emit('invalid', reason));
const answers = computed(() => new Map(draft.value.answers.map(answer => [answer.id, answer.value])));
const dialog = ref<HTMLDialogElement>();
const submitButton = ref<HTMLButtonElement>();
const focus = computed({
  get: () => draft.value.focus,
  set: value => { if (!frozen.value && value !== draft.value.focus) draft.value = { ...draft.value, focus: value }; },
});
const id = useId();
const kinds = { single: '单选题', multiple: '多选题', judge: '判断题', fill: '填空题', essay: '简答题' };
const total = computed(() => props.quiz.questions.length);
const cardEntries = computed(() => props.quiz.questions.map(item => ({ id: item.id, answered: answered(item.id) })));
const completed = computed(() => cardEntries.value.filter(item => item.answered).length);

const saveMessage = computed(() => {
  if (state.value === 'saving') return '正在保存…';
  if (state.value === 'conflict') return '草稿有冲突';
  if (state.value === 'error') return '保存未完成';
  if (dirty.value) return '有未保存的修改';
  return state.value === 'saved' || revision.value > 0 ? '已自动保存' : '作答自动保存';
});

function answered(question: string) {
  const value = answers.value.get(question);
  return typeof value === 'string' ? Boolean(value.trim()) : Boolean(value?.length);
}
function selected(question: string, option: string) {
  const value = answers.value.get(question);
  return Array.isArray(value) && value.includes(option);
}
function update(question: string, value: string | string[]) {
  const values = new Map(answers.value).set(question, value);
  draft.value = { ...draft.value, focus: question,
    answers: [...values].map(([id, value]) => ({ id, value })) };
}
function choose(question: string, option: string, multiple: boolean, checked: boolean) {
  if (!multiple) {
    update(question, [option]);
    return;
  }
  const previous = answers.value.get(question);
  const values = Array.isArray(previous) ? previous : [];
  update(question, checked ? [...values, option] : values.filter(value => value !== option));
}
function typeAnswer(question: string, event: Event) {
  const input = event.target as HTMLInputElement | HTMLTextAreaElement;
  const characters = [...input.value];
  if (characters.length > 4000) input.value = characters.slice(0, 4000).join('');
  update(question, input.value);
}
function jump(question: string, index: number) {
  focus.value = question;
  const target = document.getElementById(id + '-question-' + index);
  target?.focus();
  target?.scrollIntoView?.({ block: 'start' });
}

function confirmBlanks() {
  dialog.value?.showModal();
}

async function send(blanks: boolean) {
  if (dialog.value?.open) dialog.value.close();
  if (await submit(blanks) === 'confirm') confirmBlanks();
}

function beginSubmit() {
  if (!command.value && completed.value < total.value) confirmBlanks();
  else void send(false);
}

function returnToBlank() {
  if (dialog.value?.open) dialog.value.close();
  const index = props.quiz.questions.findIndex(item => !answered(item.id));
  if (index >= 0) jump(props.quiz.questions[index]!.id, index);
  else submitButton.value?.focus();
}

const router = inject(routerKey, undefined);
const stopGuard = router?.beforeEach(async () => {
  if (busy.value) return false;
  if (!unsaved.value || await flush()) return true;
  return window.confirm('草稿尚未保存。离开将丢失本页未保存的修改，确定离开吗？');
});
function beforeUnload(event: BeforeUnloadEvent) {
  if (!unsaved.value && !busy.value) return;
  event.preventDefault();
  event.returnValue = '';
}
onMounted(() => {
  const index = props.quiz.questions.findIndex(question => question.id === props.quiz.draft.focus);
  if (index >= 0) document.getElementById(id + '-question-' + index)?.scrollIntoView?.({ block: 'nearest' });
  window.addEventListener('beforeunload', beforeUnload);
});
onBeforeUnmount(() => {
  stopGuard?.();
  window.removeEventListener('beforeunload', beforeUnload);
});
</script>

<template>
  <QuizReview
    v-if="review"
    :review="review"
    :course="course"
    inline
    @open="emit('recap', review)"
  >
    <template
      v-if="$slots.bookmark"
      #bookmark="{ source }"
    >
      <slot
        name="bookmark"
        :source="source"
      />
    </template>
  </QuizReview>
  <template v-else>
    <header class="quiz-heading">
      <div>
        <h1>基础知识测验</h1>
        <p>共 {{ total }} 道题</p>
        <p v-if="quiz.draft.answers.length">
          继续作答 · 已恢复上次草稿
        </p>
      </div>
      <p
        class="quiz-save-status"
        role="status"
      >
        {{ saveMessage }}
      </p>
      <div
        v-if="state === 'error'"
        class="quiz-draft-warning"
        role="alert"
      >
        <p>暂时未能保存，已保留本页作答。</p>
        <button
          type="button"
          class="secondary"
          @click="flush"
        >
          重试保存
        </button>
      </div>
      <div
        v-if="state === 'conflict'"
        class="quiz-draft-warning"
        role="alert"
      >
        <p>其他标签页已更新草稿。请选择要继续使用的答案。</p>
        <button
          type="button"
          class="secondary"
          @click="resolveConflict(true)"
        >
          使用服务器草稿
        </button>
        <button
          type="button"
          class="secondary"
          @click="resolveConflict(false)"
        >
          保留本页并覆盖保存
        </button>
      </div>
    </header>
    <div class="quiz-columns">
      <QuizAnswerCard
        :entries="cardEntries"
        :completed="completed"
        :current="focus"
        @jump="jump"
      >
        <button
          ref="submitButton"
          type="button"
          class="primary quiz-submit"
          :disabled="busy"
          @click="beginSubmit"
        >
          提交
        </button>
        <p
          v-if="busy"
          class="quiz-note"
          role="status"
        >
          正在核对并提交作答…
        </p>
        <p
          v-if="feedback"
          class="quiz-note"
          role="alert"
        >
          {{ feedback }}
        </p>
      </QuizAnswerCard>
      <ol class="quiz-questions surface">
        <li
          v-for="(item, index) in quiz.questions"
          :key="item.id"
        >
          <fieldset
            :disabled="frozen"
          >
            <legend
              :id="id + '-question-' + index"
              tabindex="-1"
            >
              <span class="quiz-kind">
                <span class="quiz-number">{{ String(index + 1).padStart(2, '0') }}</span>
                <span class="quiz-kind-label">{{ kinds[item.kind] }}</span>
              </span>
              <span
                :id="id + '-prompt-' + index"
                class="quiz-prompt"
              >{{ item.prompt }}</span>
            </legend>
            <template v-if="'options' in item">
              <label
                v-for="option in visibleOptions(item.options)"
                :key="option.id"
                class="quiz-option"
                :class="{ 'is-selected': selected(item.id, option.id) }"
              >
                <input
                  :type="item.kind === 'multiple' ? 'checkbox' : 'radio'"
                  :name="id + '-answer-' + index"
                  :checked="selected(item.id, option.id)"
                  @change="choose(item.id, option.id, item.kind === 'multiple', ($event.target as HTMLInputElement).checked)"
                >
                <span class="quiz-option-letter">{{ option.letter }}</span>
                <span>{{ option.label }}</span>
              </label>
            </template>
            <input
              v-else-if="item.kind === 'fill'"
              :aria-labelledby="id + '-prompt-' + index"
              type="text"
              :value="answers.get(item.id)"
              @input="typeAnswer(item.id, $event)"
            >
            <textarea
              v-else
              :aria-labelledby="id + '-prompt-' + index"
              rows="4"
              :value="answers.get(item.id)"
              @input="typeAnswer(item.id, $event)"
            />
          </fieldset>
        </li>
      </ol>
    </div>
    <dialog
      ref="dialog"
      class="quiz-confirm"
      :aria-labelledby="id + '-confirm'"
    >
      <h4 :id="id + '-confirm'">
        {{ completed < total ? '还有 ' + (total - completed) + ' 题未答' : '请确认漏答后提交' }}
      </h4>
      <p>提交后本次答案将锁定，未答题单独记录。</p>
      <div class="quiz-confirm-actions">
        <button
          type="button"
          class="secondary"
          @click="returnToBlank"
        >
          返回第一道未答题
        </button>
        <button
          type="button"
          class="primary"
          @click="send(true)"
        >
          确认提交
        </button>
      </div>
    </dialog>
  </template>
</template>

<style scoped>
.quiz-confirm { max-width:min(420px, 90vw); border:1px solid var(--line,#dae2ef); border-radius:12px; padding:24px; }
.quiz-confirm::backdrop { background:#15213c66; }
.quiz-confirm-actions { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:8px; }
.quiz-save-status { font-size:13px; }
.quiz-draft-warning { flex-basis:100%; }
.quiz-draft-warning button { margin:4px 8px 0 0; }
.quiz-note { color:var(--muted); font-size:.875rem; }
.quiz-submit { width:100%; flex-shrink:0; }
.quiz-questions fieldset { border:0; margin:0; padding:0; min-width:0; }
.quiz-questions legend { max-width:100%; width:100%; padding:0; margin-bottom:14px; scroll-margin-top:16px; }
.quiz-kind { display:flex; align-items:center; gap:10px; min-height:29px; margin-bottom:10px; }
.quiz-number { color:var(--accent); font-size:18px; font-weight:750; font-variant-numeric:tabular-nums; }
.quiz-kind-label { padding:2px 8px; border-radius:5px; background:var(--canvas); color:var(--muted); font-size:12px; }
.quiz-prompt { display:block; white-space:pre-wrap; overflow-wrap:anywhere; font-size:clamp(16px,2vw,19px); font-weight:650; line-height:1.55; }
.quiz-option { display:flex; align-items:center; gap:9px; padding:8px 12px; margin-bottom:8px; min-height:43px; border:1px solid var(--line,#dae2ef); border-radius:7px; line-height:1.45; overflow-wrap:anywhere; }
.quiz-option { cursor:pointer; }
.quiz-option:last-child { margin-bottom:0; }
.quiz-option:hover,.quiz-option.is-selected { border-color:#bac6f4; background:#f2f4ff; }
.quiz-option input { flex:none; width:16px; height:16px; margin:0 2px 0 0; accent-color:var(--accent); }
.quiz-option-letter { min-width:18px; flex:none; font-weight:600; color:var(--muted); }
.quiz-questions input[type=text],.quiz-questions textarea { display:block; width:100%; padding:8px 11px; border:1px solid var(--line,#dae2ef); border-radius:7px; background:#fff; font:inherit; color:inherit; }
.quiz-questions input[type=text] { max-width:340px; }
.quiz-questions textarea { min-height:96px; resize:vertical; }
@media (max-width:720px) {
  .quiz-submit { margin-top:8px; }
}
</style>

<style scoped src="./quiz-paper.css" />
