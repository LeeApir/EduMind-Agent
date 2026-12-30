<script setup lang="ts">
import { computed, inject, ref, useId } from 'vue';
import type { QuizFeedback, SubmittedQuiz } from '../api/basicQuiz';

import { materialContext } from '../lessons/quizMaterials';
import QuizMaterialLinks from './QuizMaterialLinks.vue';
import {
  quizFollowupContext, reviewFollowupSource, type FollowupSource,
} from '../api/quizFollowup';
import QuizFollowupPanel from './QuizFollowupPanel.vue';
import { visibleOptions } from '../lessons/quizPresentation';
import QuizFollowupVariant from './QuizFollowupVariant.vue';

const props = defineProps<{
  item: QuizFeedback; number: number; review: SubmittedQuiz; selected?: boolean;
  showQuestion?: boolean; headingId?: string;
}>();
defineSlots<{ bookmark?(props: { source: FollowupSource }): unknown }>();
const context = inject(materialContext, undefined);
const followup = inject(quizFollowupContext, undefined);
const source = computed(() => {
  const course = followup?.course?.() ?? context?.course;
  return course && followup?.identity() ? reviewFollowupSource(course, props.review, props.item.question) : undefined;
});
const kinds = {single: '单选题', multiple: '多选题', judge: '判断题', fill: '填空题', essay: '简答题'};
const opened = ref(props.selected || props.item.result !== 'correct');
const id = useId();
const results = { correct: '✓ 正确', incorrect: '✗ 错误', self: '待自评', blank: '未答' };
const descriptors = { difficulty: '难度', importance: '重要度', novelty: '创新度', breadth: '综合度' };

function reference() {
  const { question, reference } = props.item;
  if (typeof reference === 'string') return reference;
  if ('options' in question) return question.options.filter(option => reference.includes(option.id)).map(option => option.label).join('、');
  return '';
}
</script>

<template>
  <div
    class="quiz-feedback"
    :class="'quiz-feedback--' + item.result"
  >
    <div
      v-if="showQuestion || source"
      class="quiz-type-row"
    >
      <h4
        :id="headingId"
        tabindex="-1"
      >
        {{ String(number).padStart(2, '0') }} · {{ kinds[item.question.kind] }}
      </h4>
      <QuizFollowupPanel
        v-if="source"
        kind="explanation"
        :source="source"
        :blank="item.result === 'blank'"
      />
    </div>
    <template v-if="showQuestion">
      <p class="quiz-reference">
        {{ item.question.prompt }}
      </p>
      <template v-if="'options' in item.question">
        <label
          v-for="option in visibleOptions(item.question.options)"
          :key="option.id"
          class="quiz-review-option"
        >
          <input
            :type="item.question.kind === 'multiple' ? 'checkbox' : 'radio'"
            :name="id + '-original'"
            :checked="Array.isArray(item.response) && item.response.includes(option.id)"
            disabled
          >
          <span class="quiz-option-letter">{{ option.letter }}</span>
          <span>{{ option.label }}</span>
        </label>
      </template>
      <p v-else>
        我的回答 · {{ item.response ?? '未答' }}
      </p>
    </template>
    <div class="quiz-feedback-actions">
      <button
        type="button"
        class="secondary quiz-feedback-toggle"
        :aria-label="(opened ? '收起' : '展开') + '第 ' + number + ' 题解析，' + results[item.result]"
        :aria-expanded="opened"
        :aria-controls="id"
        @click="opened = !opened"
      >
        <span aria-hidden="true">{{ opened ? '▾' : '▸' }}</span>
        {{ results[item.result] }}
      </button>
      <QuizFollowupVariant
        v-if="source && item.result === 'incorrect'"
        :source="source"
      />
    </div>
    <section
      v-show="opened"
      :id="id"
      class="quiz-explanation"
      :aria-label="'第 ' + number + ' 题解析'"
    >
      <h5>{{ item.question.kind === 'essay' ? '参考答案' : '正确答案' }}</h5>
      <p class="quiz-reference">
        {{ reference() }}
      </p>
      <slot
        v-if="source && item.result === 'self' && !followup?.identity()?.guest"
        name="bookmark"
        :source="source"
      />
      <h5>答案解析</h5>
      <p class="quiz-reference">
        {{ item.explanation }}
      </p>
      <p>相关知识点 · {{ item.topics.map(topic => topic.name).join('、') }}</p>
      <template v-if="context && opened">
        <QuizMaterialLinks
          v-for="topic in item.topics"
          :key="topic.id"
          :context="context"
          :topic="topic"
          :review="review"
          :question="item.question.id"
        />
      </template>
      <dl class="quiz-dimensions">
        <div
          v-for="(label, key) in descriptors"
          :key="key"
        >
          <dt>{{ label }}</dt>
          <dd>{{ item.dimensions[key] }}</dd>
        </div>
      </dl>
    </section>
  </div>
</template>

<style scoped>
.quiz-type-row,.quiz-feedback-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.quiz-type-row { margin-bottom:8px; }
.quiz-type-row h4 { flex:1; min-width:max-content; margin:0; color:var(--accent); scroll-margin-top:16px; }
.quiz-type-row :deep(.followup-trigger) { margin-inline-start:auto; justify-content:flex-end; }
.quiz-review-option { display:flex; align-items:baseline; gap:10px; padding:9px 12px; margin-bottom:6px; border:1px solid var(--line,#dae2ef); border-radius:8px; overflow-wrap:anywhere; }
.quiz-review-option input { flex:none; accent-color:var(--accent); }
.quiz-option-letter { min-width:18px; flex:none; font-weight:600; color:var(--muted); }
.quiz-review-option:has(input:checked) { background:#f2f4ff; border-color:#bac6f4; }
.quiz-type-row + .quiz-reference { font-size:clamp(16px,2vw,19px); font-weight:650; line-height:1.55; }
.quiz-feedback--correct .quiz-feedback-toggle { color:#176447; }
.quiz-feedback--incorrect .quiz-feedback-toggle { color:#a53435; }
.quiz-explanation { margin-top:10px; padding:12px 16px; background:var(--surface-2,#f3f6fa); border-radius:8px; }
.quiz-explanation h5 { margin:0 0 4px; font-size:.9rem; }
.quiz-reference { white-space:pre-wrap; overflow-wrap:anywhere; margin-top:0; }
.quiz-dimensions { display:flex; flex-wrap:wrap; gap:12px 24px; }
.quiz-dimensions dt { color:var(--muted); }
.quiz-dimensions dd { margin:4px 0 0; }
</style>
