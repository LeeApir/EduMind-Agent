<script setup lang="ts">
import { shallowRef, watch } from 'vue';

const props = defineProps<{ course: string; owner: string; version: string; revision: string }>();
const levels = {
  unassessed: '待评估', not_mastered: '尚未掌握', initial: '初步掌握',
  basic: '基本掌握', proficient: '熟练掌握',
};
interface Basis {
  attempt_id: string;
  prompt: string;
  result: 'correct' | 'incorrect';
}
interface Target {
  target_id: string;
  level: keyof typeof levels;
  review_suggested: boolean;
  evidence: Basis[];
}
interface Topic {
  topic_id: string;
  name: string;
  level: keyof typeof levels;
  assessed_target_count: number;
  target_count: number;
  evidence_count: number;
  review_suggested: boolean;
  targets: Target[];
}
const topics = shallowRef<Topic[]>([]);
watch(() => [props.course, props.owner, props.version, props.revision], async (_, __, cleanup) => {
  const { course, version } = props;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  topics.value = [];
  try {
    const result = await fetch('/api/courses/' + encodeURIComponent(course) + '/mastery', {
      credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
    });
    if (!result.ok) return;
    const data = await result.json();
    if (!controller.signal.aborted && data.course_id === course
      && data.course_version === version && Array.isArray(data.topics)) {
      topics.value = data.topics;
    }
  } catch {
    // Quiz feedback remains readable when the supplementary projection is unavailable.
  }
}, { immediate: true });
</script>

<template>
  <section
    v-if="topics.length"
    class="mastery-summary"
    aria-label="本课知识点掌握度"
  >
    <h4>本课知识点掌握度</h4>
    <details
      v-for="topic in topics"
      :key="topic.topic_id"
    >
      <summary>
        <strong>{{ topic.name }} · {{ levels[topic.level] }}</strong>
        <span>已评 {{ topic.assessed_target_count }}/{{ topic.target_count }} · {{ topic.evidence_count }} 次有效作答</span>
        <span v-if="topic.review_suggested">建议复习</span>
      </summary>
      <ul>
        <li
          v-for="target in topic.targets"
          :key="target.target_id"
        >
          {{ target.target_id }} · {{ levels[target.level] }}<span v-if="target.review_suggested"> · 建议复习</span>
          <ul v-if="target.evidence.length">
            <li
              v-for="item in target.evidence"
              :key="item.attempt_id"
            >
              {{ item.prompt }} · {{ item.result === 'correct' ? '答对' : '答错' }}
            </li>
          </ul>
        </li>
      </ul>
    </details>
  </section>
</template>

<style scoped>
.mastery-summary { margin-block: 1rem; color: var(--text); overflow-wrap: anywhere; }
h4 { margin-block: 0 .5rem; }
details { border-top: 1px solid var(--border); }
summary { padding-block: .55rem; cursor: pointer; }
summary span { margin-inline-start: .6rem; color: var(--muted); }
ul { padding-inline-start: 1.4rem; }
</style>
