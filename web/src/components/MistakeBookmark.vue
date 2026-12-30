<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue';
import { bookmarkMistake, MistakesReadError, type MistakeBookmarkSource, type MistakeEntry } from '../api/mistakes';
import { SessionError } from '../api/auth';

const props = defineProps<{ owner: string | null; source: MistakeBookmarkSource }>();
const emit = defineEmits<{ bookmarked: [entry: MistakeEntry]; revoked: [] }>();
const saved = ref(false);
const busy = ref(false);
const message = ref('');
let request: AbortController | undefined;
let key: string | undefined;

watch(() => [props.owner, props.source.course_id, props.source.course_version, props.source.paper_id,
  props.source.submission_id, props.source.question_id, props.source.version], () => {
  request?.abort();
  key = undefined;
  saved.value = busy.value = false;
  message.value = '';
}, { flush: 'sync' });
onBeforeUnmount(() => request?.abort());

async function save() {
  if (!props.owner || saved.value || busy.value) return;
  const current = request = new AbortController();
  busy.value = true;
  message.value = '';
  try {
    key ??= crypto.randomUUID();
    const entry = await bookmarkMistake(props.source, props.owner, key,
      AbortSignal.any([current.signal, AbortSignal.timeout(15000)]));
    if (current.signal.aborted) return;
    saved.value = true;
    emit('bookmarked', entry);
  } catch (error) {
    if (current.signal.aborted) return;
    if ((error instanceof MistakesReadError || error instanceof SessionError) && error.status < 500) {
      key = undefined;
      if ([401, 403, 404].includes(error.status)) emit('revoked');
      message.value = '此题当前无法收藏，请重新打开原卷。';
    } else {
      message.value = '收藏结果暂未确认，可以重试。';
    }
  } finally {
    if (!current.signal.aborted) busy.value = false;
  }
}
</script>

<template>
  <div v-if="owner">
    <button
      v-if="!saved"
      class="secondary"
      type="button"
      :disabled="busy"
      @click="save"
    >
      {{ busy ? '正在收藏…' : '收藏到错题本' }}
    </button>
    <span
      v-else
      role="status"
    >已收藏到错题本</span>
    <p
      v-if="message"
      role="status"
    >
      {{ message }}
    </p>
  </div>
</template>
