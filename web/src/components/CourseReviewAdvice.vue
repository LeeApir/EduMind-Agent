<script setup lang="ts">
import { computed, ref, shallowRef, useId, watch } from 'vue';
import { readAnalysisAttempt, sources, type AttemptRef } from '../api/courseAnalysis';
import { readCourseRecommendations, readCourseEvaluationStatus, type CourseAdvice, type ExtensionCard } from '../api/courseRecommendations';
import { FreeCourseError } from '../api/freeCourses';

const props = defineProps<{ course: string; owner: string; version: string; topicIds: string[] }>();
const emit = defineEmits<{
  original: [ref: AttemptRef, event: MouseEvent];
  topic: [id: string, event: MouseEvent];
  revoked: [];
  extensions: [cards: ExtensionCard[]];
}>();

const titleId = useId();

type EvidenceLink = { ref: AttemptRef; position: number };
const advice = shallowRef<CourseAdvice | null>(null);
const evidence = shallowRef<EvidenceLink[]>([]);
const issue = ref<'error' | 'unavailable'>();
const pending = ref(false);
const evaluationStatus = ref<Awaited<ReturnType<typeof readCourseEvaluationStatus>>>();
const evaluationText = computed(() => {
  if (!evaluationStatus.value || advice.value?.basis === 'reviewed_evaluation') return '';
  if (evaluationStatus.value === 'generating') return 'AI 评价正在生成。';
  if (evaluationStatus.value === 'unknown') return 'AI 评价状态待确认。';
  return 'AI 评价暂不可用。';
});
const reload = ref(0);
const action = computed(() => {
  const step = advice.value?.next_step;
  return step?.kind === 'open_original' ? (evidence.value.length ? step : null)
    : step && props.topicIds.includes(step.topic_id) ? step : null;
});

function perform(event: MouseEvent) {
  const step = action.value;
  if (step?.kind === 'open_original' && evidence.value[0]) {
    emit('original', evidence.value[0].ref, event);
  } else if (step && step.kind !== 'open_original') {
    emit('topic', step.topic_id, event);
  }
}

function label(entry: EvidenceLink) {
  return '查看原题 · ' + sources[entry.ref.source] + '第 ' + String(entry.position).padStart(2, '0') + ' 题';
}

watch(() => [props.owner, props.course, props.version, reload.value] as const, async ([owner, course, version], _, cleanup) => {
  const request = new AbortController();
  cleanup(() => request.abort());
  advice.value = null;
  evidence.value = [];
  issue.value = undefined;
  evaluationStatus.value = undefined;
  pending.value = Boolean(owner);
  emit('extensions', []);
  if (!owner) return;
  const signal = AbortSignal.any([request.signal, AbortSignal.timeout(15000)]);
  try {
    const { advice: current, extensions } = await readCourseRecommendations(course, version, signal);
    signal.throwIfAborted();
    emit('extensions', extensions);
    const links = await Promise.all((current?.refs ?? []).map(async ref => {
      const detail = await readAnalysisAttempt(ref, signal);
      if (!detail.saved || (detail.saved.result !== 'correct' && detail.saved.result !== 'incorrect')) {
        throw new FreeCourseError(404, 'RECOMMENDATION_EVIDENCE_UNAVAILABLE');
      }
      return { ref, position: detail.position };
    }));
    signal.throwIfAborted();
    advice.value = current;
    evidence.value = links;
    if (current?.basis !== 'reviewed_evaluation') {
      void readCourseEvaluationStatus(course, version, signal).then(status => {
        if (!signal.aborted) evaluationStatus.value = status;
      }).catch(() => { /* Verified advice remains readable without an evaluation status. */ });
    }
  } catch (error) {
    if (request.signal.aborted) return;
    const status = error instanceof FreeCourseError ? error.status : 0;
    if (status === 401 || status === 403) emit('revoked');
    issue.value = status === 404 || status === 409 ? 'unavailable' : 'error';
  } finally {
    if (!request.signal.aborted) pending.value = false;
  }
}, { immediate: true, flush: 'sync' });
</script>

<template>
  <section
    class="surface course-advice"
    :class="{ 'is-reviewed': advice?.basis === 'reviewed_evaluation' }"
    :aria-labelledby="titleId"
    :aria-busy="pending"
  >
    <span v-if="advice?.basis === 'reviewed_evaluation'" class="advice-icon" aria-hidden="true">✧</span>
    <div class="advice-content">
      <h2 :id="titleId">
        {{ advice?.basis === 'reviewed_evaluation' ? 'AI 学习建议' : '复习建议' }}
      </h2>
      <p
        v-if="evaluationText"
        role="status"
      >
        {{ evaluationText }}
      </p>
      <p
        v-if="pending"
        role="status"
      >
        正在读取本课建议。
      </p>
      <template v-else-if="issue">
        <p role="status">
          本课建议暂不可用。仍可查看知识点明细和测验记录。
        </p>
        <button
          type="button"
          class="secondary"
          @click="reload++"
        >
          重新读取建议
        </button>
      </template>
      <p v-else-if="!advice">
        本课暂无可提供的复习建议。
      </p>
      <template v-else>
        <p v-if="advice.basis === 'verified_facts'" class="advice-source">依据本课已核实的作答记录</p>
        <p class="advice-summary">
          {{ advice.summary }}
        </p>
        <button
          v-if="action"
          type="button"
          class="secondary advice-action"
          @click="perform"
        >
          {{ action.label }}
        </button>
        <ul v-if="evidence.length">
          <li
            v-for="entry in evidence"
            :key="entry.ref.source + ':' + entry.ref.attempt_id"
          >
            <button
              class="advice-original"
              type="button"
              @click="emit('original', entry.ref, $event)"
            >
              {{ label(entry) }} <span aria-hidden="true">›</span>
            </button>
          </li>
        </ul>
      </template>
    </div>
  </section>
</template>

<style scoped>
.course-advice { display:flex; align-items:flex-start; gap:14px; padding:clamp(16px,3vw,24px); min-width:0; background:#f1f3ff; border-color:#dee4fa; }
.advice-content { flex:1; min-width:0; }
.advice-icon { display:grid; place-items:center; flex:none; width:36px; height:36px; border-radius:10px; color:var(--accent); background:#e5eaff; font-size:23px; }
.advice-source { font-size:13px; }
h2 { margin: 0 0 12px; font-size: 18px; }
p { margin: 0 0 12px; color: var(--muted, #536078); }
p:last-child { margin-bottom: 0; }
.advice-summary { color: var(--ink, #222e46); line-height: 1.65; }
ul { list-style: none; padding: 0; margin: 10px 0 0; display: flex; flex-wrap: wrap; gap: 4px 16px; }
.advice-original {
  border: 0; background: none; padding: 6px 2px; cursor: pointer;
  font: inherit; color: var(--accent, #354ab7); text-decoration: underline; text-underline-offset: 2px;
}
.advice-original:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 2px; }
</style>
