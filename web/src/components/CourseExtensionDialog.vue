<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, useId } from 'vue';
import { FreeCourseError } from '../api/freeCourses';
import { readExtensionChoice, type ExtensionChoice, type ExtensionScope } from '../api/courseRecommendations';

const props = defineProps<{
  scope: ExtensionScope;
  title: string;
  initial?: ExtensionChoice;
  allowGeneration?: boolean;
  proceed: (choice: ExtensionChoice, signal: AbortSignal) => Promise<void>;
}>();
const emit = defineEmits<{ close: []; invalidated: [] }>();
const heading = useId();
const dialog = ref<HTMLDialogElement>();
const cancelButton = ref<HTMLButtonElement>();
const choice = shallowRef(props.initial);
const pending = ref(!props.initial);
const error = ref('');
const lifetime = new AbortController();
const action = computed(() => {
  if (choice.value?.kind === 'open_existing') return '进入课堂';
  if (choice.value?.kind === 'resume_existing') return '继续学习';
  if (choice.value?.kind === 'propose_generation' && props.allowGeneration) return '生成课程';
  return '';
});
const position = computed(() => {
  if (choice.value?.kind !== 'resume_existing') return '';
  return choice.value.position.kind === 'classroom' ? '可恢复上次观看位置' : '可恢复上次阅读位置';
});

function sameAction(before: ExtensionChoice, after: ExtensionChoice) {
  if (before.kind !== after.kind) return false;
  if (before.kind === 'propose_generation' && after.kind === 'propose_generation') {
    return before.goal === after.goal;
  }
  if ('target' in before && 'target' in after) {
    return JSON.stringify(before.target) === JSON.stringify(after.target);
  }
  return false;
}

async function resolve(confirmed?: ExtensionChoice) {
  const signal = AbortSignal.any([lifetime.signal, AbortSignal.timeout(15000)]);
  pending.value = true;
  error.value = '';
  if (confirmed) choice.value = undefined;
  try {
    const fresh = await readExtensionChoice(props.scope, signal);
    signal.throwIfAborted();
    if (confirmed && sameAction(confirmed, fresh)) {
      await props.proceed(fresh, signal);
      return;
    }
    choice.value = fresh;
    if (confirmed) error.value = '课程选项已更新，请重新选择。';
  } catch (failure) {
    if (lifetime.signal.aborted) return;
    choice.value = undefined;
    if (failure instanceof FreeCourseError && [401, 403, 404, 409].includes(failure.status)) {
      emit('invalidated');
      return;
    }
    error.value = '暂时无法核对课程，请重新读取。';
  } finally {
    if (!lifetime.signal.aborted) pending.value = false;
  }
}

function retry() {
  if (!pending.value) void resolve();
}

function confirm() {
  if (!pending.value && choice.value && action.value) void resolve(choice.value);
}

function close() {
  lifetime.abort();
  dialog.value?.close();
  emit('close');
}

onMounted(() => {
  dialog.value?.showModal();
  cancelButton.value?.focus({ preventScroll: true });
  if (!props.initial) void resolve();
});
onBeforeUnmount(() => {
  lifetime.abort();
  dialog.value?.close();
});
</script>

<template>
  <dialog
    ref="dialog"
    class="extension-dialog"
    :aria-labelledby="heading"
    @cancel.prevent="close"
    @click.self="close"
  >
    <div class="extension-choice">
      <header>
        <h2 :id="heading">
          {{ choice?.title ?? title }}
        </h2>
        <button
          type="button"
          class="secondary"
          @click="close"
        >
          关闭
        </button>
      </header>
      <p
        v-if="pending"
        role="status"
      >
        正在核对可用课程。
      </p>
      <p
        v-if="error"
        role="status"
      >
        {{ error }}
      </p>
      <dl v-if="choice">
        <div><dt>推荐理由</dt><dd>{{ choice.relation }}</dd></div>
        <div><dt>预期收获</dt><dd>{{ choice.outcome }}</dd></div>
      </dl>
      <p v-if="choice?.kind === 'open_existing'">
        已有课程 · 从头开始
      </p>
      <p v-else-if="position">
        已有课程 · {{ position }}
      </p>
      <p v-else-if="choice?.kind === 'propose_generation' && allowGeneration">
        新主题 · 前往首页确认目标后提交
      </p>
      <p v-else-if="choice">
        当前没有可打开的课程。
      </p>
      <footer>
        <button
          ref="cancelButton"
          type="button"
          class="secondary"
          @click="close"
        >
          取消
        </button>
        <button
          v-if="action"
          type="button"
          class="primary"
          :disabled="pending"
          @click="confirm"
        >
          {{ action }}
        </button>
        <button
          v-else-if="error && !choice"
          type="button"
          class="secondary"
          :disabled="pending"
          @click="retry"
        >
          重新读取
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
.extension-dialog {
  padding: 0; width: min(510px, calc(100% - 32px)); max-height: calc(100% - 32px);
  border: 1px solid var(--line, #dce2ed); border-radius: 14px;
  color: var(--ink, #222e46); background: var(--surface, #fff);
}
.extension-dialog::backdrop { background: rgb(28 38 63 / 38%); }
.extension-choice { padding: clamp(16px, 4vw, 26px); overflow-wrap: anywhere; }
header, footer { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
header { justify-content: space-between; }
footer { justify-content: flex-end; margin-top: 20px; }
h2 { margin: 0; font-size: 20px; }
dl { display:grid; gap:12px; margin:18px 0; }
dl div { padding:12px 14px; background:var(--canvas,#f5f7fb); border-radius:9px; }
dt { font-weight: 600; }
dd { margin: 4px 0 0; }
dd, p { color: var(--muted, #536078); line-height: 1.6; }
</style>
