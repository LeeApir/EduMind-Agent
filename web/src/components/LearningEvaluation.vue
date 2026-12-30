<script setup lang="ts">
import { computed } from 'vue';
import type { AttemptRef } from '../api/courseAnalysis';
import type { Evaluation } from '../api/learningProfile';

const props = defineProps<{ evaluation: Evaluation; course: string; timeZone: string }>();
defineEmits<{ original: [ref: AttemptRef] }>();
const states = {
  waiting_for_evidence: '完成有客观评分的独立作答后，可以查看学习评价。',
  not_generated: '本课暂无学习评价。',
  generating: '正在生成学习评价。',
  unknown: '本次评价结果待确认。',
  ready: '',
  failed: '本次评价生成失败。',
  unavailable: '学习评价暂不可用。',
};
const result = computed(() => props.evaluation.result);
const time = computed(() => result.value && new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: props.timeZone,
}).format(new Date(result.value.as_of)));
const sections = { summary: '', strengths: '表现较好', next_steps: '建议加强' } as const;
</script>

<template>
  <section
    class="profile-surface evaluation"
    aria-label="AI 学习评价"
  >
    <h2><span class="evaluation-icon" aria-hidden="true">✧</span> AI 学习评价</h2>
    <p
      v-if="states[evaluation.state]"
      class="evaluation-note"
      role="status"
    >
      {{ states[evaluation.state] }}
    </p>
    <template v-if="result">
      <p class="muted">
        {{ evaluation.is_stale ? '上次评价 · 依据早于当前作答' : '本次评价' }} · {{ time }}
      </p>
      <template
        v-for="(label, key) in sections"
        :key="key"
      >
        <template v-if="result[key].length">
          <h3 v-if="label">
            {{ label }}
          </h3>
          <p
            v-for="(claim, index) in result[key]"
            :key="index"
          >
            {{ claim.text }}
            <button
              v-for="(ref, i) in claim.refs"
              :key="ref.attempt_id"
              type="button"
              @click="$emit('original', ref)"
            >
              {{ ref.source === 'basic_quiz' ? '第 ' + claim.positions[i] + ' 题'
                : ref.source === 'variant' ? '加练原题' : '个性化练习原题' }}
            </button>
          </p>
        </template>
      </template>
    </template>
    <RouterLink :to="{ name: 'mistakes', query: { course } }">
      查看错题 ›
    </RouterLink>
  </section>
</template>

<style scoped>
.evaluation { overflow-wrap:anywhere; }
.evaluation-icon { color:var(--accent); }
.evaluation-note { padding:9px 12px; background:var(--canvas); border-inline-start:2px solid #c5cff6; border-radius:0 7px 7px 0; }
h2 { margin: 0 0 10px; font-size: 18px; }
h3 { margin: 24px 0 8px; font-size: 16px; }
p { line-height: 1.7; }
.muted { color: var(--muted, #536078); font-size: 14px; }
button {
  margin-inline-start: 8px;
  padding: 4px;
  border: none;
  color: var(--accent, #354ab7);
  background: transparent;
  font: inherit;
  cursor: pointer;
}
a { color: var(--accent, #354ab7); }
</style>
