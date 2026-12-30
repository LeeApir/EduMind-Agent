<script setup lang="ts">
import { automaticHint, pendingHint } from '../lessons/generationStatus';
import { computed, inject, nextTick, ref, useId, watch } from 'vue';
import { followupPath, quizFollowupContext, type FollowupKind, type FollowupSource } from '../api/quizFollowup';
import { useQuizFollowup } from '../api/quizFollowupSession';

const props = defineProps<{ kind: FollowupKind; source: FollowupSource; blank?: boolean }>();
const emit = defineEmits<{ mistake: [] }>();
const context = inject(quizFollowupContext, undefined);
const identity = computed(() => context?.identity());
const input = ref<string | string[]>('');
const trigger = ref<HTMLButtonElement>();
const panel = ref<HTMLElement>();
const id = useId();
const { state, pending, opened, busy, notice, invalidAnswer, blocked, show, close, start, submit, refresh } = useQuizFollowup({
  source: () => props.source,
  kind: () => props.kind,
  identity: () => identity.value,
  clearInput: () => { input.value = ''; },
  invalid: () => context?.invalid?.(),
});
const variant = computed(() => props.kind === 'variant');
const label = computed(() => !variant.value ? 'AI 讲解'
  : state.value?.state === 'submitted' ? '查看加练反馈'
  : state.value && state.value.state !== 'idle' ? '继续加练' : '再练一题');
const question = computed(() => state.value?.state === 'ready' && 'question' in state.value ? state.value.question : undefined);
const explanation = computed(() => state.value?.state === 'ready' && 'text' in state.value ? state.value.text : undefined);
const result = computed(() => state.value?.state === 'submitted' ? state.value.feedback : undefined);
const checked = computed(() => new Set(Array.isArray(input.value) ? input.value : []));
const hasAnswer = computed(() => Array.isArray(input.value) ? input.value.length > 0 : Boolean(input.value.trim()));
function displayAnswer(reference: string | string[] | null) {
  if (!result.value || !reference) return '';
  const {question} = result.value;
  return typeof reference === 'string' ? reference
    : 'options' in question ? question.options.filter(option => reference.includes(option.id)).map(option => option.label).join('、')
      : '';
}
const reference = computed(() => displayAnswer(result.value?.reference ?? null));

watch(() => [identity.value?.owner, identity.value?.guest, followupPath(props.source, props.kind),
  props.source.course_version, props.source.paper_id, props.source.version], () => {
  if (variant.value && identity.value && !identity.value.guest) void refresh();
}, {immediate: true, flush: 'post'});

function choose(option: string, multiple: boolean, selected: boolean) {
  if (!multiple) {
    input.value = [option];
  } else {
    const selection = new Set(checked.value);
    if (selected) selection.add(option);
    else selection.delete(option);
    input.value = [...selection].sort();
  }
}
function send() {
  if (!question.value || (!hasAnswer.value && !pending.value?.answer)) return;
  void submit({question_id: question.value.id, version: question.value.version, value: input.value});
}
function returnToTrigger() {
  if (result.value?.result === 'incorrect') emit('mistake');
  close();
  if (variant.value) void refresh();
  void nextTick(() => trigger.value?.focus());
}
function activate() {
  if (!identity.value || busy.value || blocked.value || props.blank) return;
  if (identity.value.guest) {
    if (!variant.value) context?.login();
    return;
  }
  if (opened.value) {
    returnToTrigger();
    return;
  }
  void show();
}
watch(opened, async value => {
  if (!value) return;
  await nextTick();
  if (!opened.value || !panel.value) return;
  if (variant.value) {
    const dialog = panel.value as HTMLDialogElement;
    if (!dialog.open && typeof dialog.showModal === 'function') dialog.showModal();
    else if (!dialog.open) dialog.setAttribute('open', '');
  }
  if (!variant.value) panel.value.focus();
});
</script>

<template>
  <template v-if="context && identity && (!variant || !identity.guest)">
    <span class="followup-trigger">
      <button
        ref="trigger"
        type="button"
        class="secondary"
        :disabled="blank || blocked"
        :aria-expanded="opened"
        :aria-controls="opened ? id : undefined"
        :aria-describedby="blank || blocked ? id + '-reason' : undefined"
        @click.stop="activate"
      >
        {{ label }}
      </button>
      <small
        v-if="blank || blocked"
        :id="id + '-reason'"
      >{{ blank ? '未作答，暂无本人答案可讲解' : '当前无法访问该题' }}</small>
    </span>
    <component
      :is="variant ? 'dialog' : 'section'"
      v-if="opened"
      :id="id"
      ref="panel"
      class="followup-panel"
      :class="{ 'followup-dialog': variant }"
      :aria-labelledby="id + '-title'"
      :tabindex="variant ? undefined : -1"
      @cancel.prevent="returnToTrigger"
      @keydown.esc.stop.prevent="returnToTrigger"
      @click.stop
    >
      <header class="followup-top">
        <h5 :id="id + '-title'">
          {{ variant ? '单题加练' : 'AI 讲解' }}
        </h5>
        <button
          type="button"
          class="secondary"
          @click.stop="returnToTrigger"
        >
          {{ variant ? '返回原题' : '收起讲解' }}
        </button>
      </header>
      <p
        v-if="busy || state?.state === 'running'"
        role="status"
      >
        {{ state?.state === 'running' ? '正在准备并审核。' + (state.auto_recovering ? automaticHint : '进度会自动更新。') : '正在读取状态…' }}
      </p>
      <p
        v-if="notice"
        role="alert"
      >
        {{ notice }}
      </p>
      <button
        v-if="notice && !busy && !pending?.answer && !invalidAnswer"
        type="button"
        class="secondary"
        @click="refresh"
      >
        重新读取
      </button>
      <template v-else-if="state?.state === 'unknown'">
        <p role="status">
          {{ pendingHint }}
        </p>
        <button
          type="button"
          class="secondary"
          :disabled="busy"
          @click="refresh"
        >
          重新查看状态
        </button>
      </template>
      <template v-else-if="state?.state === 'failed'">
        <p role="status">
          {{ state.reason === 'authorization' ? '当前没有继续生成的权限。'
            : state.reason === 'review' ? '本次内容未通过审核或审核中断。' : '本次准备中断。' }}
          {{ state.retryable ? '可以继续生成。' : '暂时无法继续生成。' }}
        </p>
        <button
          v-if="state.retryable && !notice"
          type="button"
          class="secondary"
          :disabled="busy"
          @click="start"
        >
          继续生成
        </button>
      </template>
      <button
        v-else-if="variant && !busy && state?.state === 'idle' && !notice"
        type="button"
        class="secondary"
        @click="start"
      >
        {{ pending ? '确认原操作' : '开始生成' }}
      </button>
      <button
        v-else-if="!busy && !state"
        type="button"
        class="secondary"
        @click="refresh"
      >
        重新读取
      </button>
      <p
        v-if="explanation && !busy && !notice"
        class="followup-text"
      >
        {{ explanation }}
      </p>
      <form
        v-if="question && (!notice || pending?.answer || invalidAnswer)"
        @submit.prevent="send"
      >
        <fieldset :disabled="busy || !!pending?.answer">
          <legend>{{ question.prompt }}</legend>
          <template v-if="'options' in question">
            <label
              v-for="option in question.options"
              :key="option.id"
              class="followup-choice"
            >
              <input
                :type="question.kind === 'multiple' ? 'checkbox' : 'radio'"
                :name="id + '-answer'"
                :checked="checked.has(option.id)"
                @change="choose(option.id, question.kind === 'multiple', ($event.target as HTMLInputElement).checked)"
              >
              {{ option.label }}
            </label>
          </template>
          <label
            v-else
            class="followup-fill"
          >
            你的答案
            <input
              v-model="input"
              type="text"
              maxlength="4000"
              autocomplete="off"
            >
          </label>
        </fieldset>
        <button
          type="submit"
          class="primary"
          :disabled="busy || (!hasAnswer && !pending?.answer)"
        >
          {{ pending?.answer ? '重试提交' : '提交这一题' }}
        </button>
        <button
          v-if="pending?.answer"
          type="button"
          class="secondary"
          :disabled="busy"
          @click="refresh"
        >
          重新读取结果
        </button>
      </form>
      <section
        v-if="result && !busy && !notice"
        class="followup-text"
        aria-label="加练反馈"
      >
        <p>{{ result.question.prompt }}</p>
        <p role="status">
          {{ result.result === 'correct' ? '答对了' : '答错了' }}
        </p>
        <p>你的答案 · {{ displayAnswer(result.response) }}</p>
        <p>正确答案 · {{ reference }}</p>
        <p>{{ result.explanation }}</p>
      </section>
    </component>
  </template>
</template>

<style scoped>
.followup-trigger { display:inline-flex; flex-wrap:wrap; gap:4px 8px; align-items:center; max-width:100%; }
.followup-trigger small { color:var(--muted,#536277); }
.followup-panel { flex:1 0 100%; min-width:0; box-sizing:border-box; background:var(--surface-2,#f3f6fa); margin:0; padding:12px 16px; border-radius:8px; color:var(--text,#172536); }
.followup-top { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
.followup-top h5 { font-size:1rem; margin:0; }
.followup-dialog { inset:0; margin:auto; width:min(560px,calc(100vw - 32px)); max-height:calc(100dvh - 32px); overflow:auto; border:1px solid var(--line,#dae2ef); box-shadow:0 12px 35px #15213c38; }
.followup-dialog::backdrop { background:#15213c66; }
.followup-text,legend { white-space:pre-wrap; overflow-wrap:anywhere; }
fieldset { border:0; padding:0; margin:14px 0; min-width:0; }
legend { font-weight:600; margin-bottom:6px; }
.followup-choice,.followup-fill { display:block; padding:6px 0; }
.followup-fill input { display:block; margin-top:6px; width:100%; box-sizing:border-box; }
form button + button { margin-inline-start:6px; }
</style>
