<script setup lang="ts">
import { computed, inject, onMounted, ref, useId } from 'vue';
import { RouterLink, routerKey } from 'vue-router';
import type { SubmittedQuiz } from '../api/basicQuiz';
import { quizFollowupContext, type FollowupSource } from '../api/quizFollowup';
import { courseLocation } from '../router';
import BasicQuizFeedback from './BasicQuizFeedback.vue';
import QuizAnswerCard from './QuizAnswerCard.vue';

const props = defineProps<{ review: SubmittedQuiz; course: string; question?: string; inline?: boolean }>();
defineSlots<{ bookmark?(props: { source: FollowupSource }): unknown }>();
const emit = defineEmits<{ open: [question: string] }>();
const router = inject(routerKey, undefined);
const followup = inject(quizFollowupContext, undefined);
const privateActions = computed(() => {
  const identity = followup?.identity();
  return Boolean(router && identity && !identity.guest);
});
const id = useId();
const results = ref<HTMLElement>();
const current = ref(props.question);
const fullPaper = computed(() => props.inline || Boolean(props.question));
const labels = { correct: '答对', incorrect: '答错', self: '待自评', blank: '未答' };
const totals = computed(() => Object.entries(labels).map(([result, label]) => ({
  result, label, value: props.review.results.filter(value => value === result).length,
})));
const entries = computed(() => props.review.items.map(item => ({ id: item.question.id, result: item.result })));
const mistakes = computed(() => props.review.items.flatMap((item, index) =>
  item.result === 'incorrect' ? [{ item, number: index + 1 }] : []));

function focusQuestion(questionId: string, index: number) {
  current.value = questionId;
  const target = document.getElementById(id + '-' + index);
  target?.focus({ preventScroll: true });
  target?.scrollIntoView?.({ block: 'start' });
}

onMounted(() => {
  const index = props.review.items.findIndex(item => item.question.id === props.question);
  if (props.question && index >= 0) {
    focusQuestion(props.question, index);
  } else if (props.inline) {
    results.value?.focus();
  }
});
</script>

<template>
  <section
    ref="results"
    class="quiz-heading"
    tabindex="-1"
    aria-label="本次测验结果"
  >
    <div>
      <h1>{{ fullPaper ? '基础知识测验' : '基础知识测验复盘' }}</h1>
      <p>共 {{ review.items.length }} 道题</p>
      <dl
        v-if="fullPaper"
        class="review-counts"
      >
        <div
          v-for="entry in totals"
          :key="entry.result"
          :class="'count-' + entry.result"
        >
          <dt>{{ entry.label }}</dt>
          <dd>{{ entry.value }} 题</dd>
        </div>
      </dl>
    </div>
    <RouterLink
      v-if="fullPaper && privateActions"
      class="secondary"
      :to="courseLocation(course, 'analysis')"
    >
      课程学习分析
    </RouterLink>
    <section
      v-if="!fullPaper"
      class="surface quiz-recap"
      aria-label="基础知识测验已完成"
    >
      <div class="recap-title">
        <h2>基础知识测验</h2>
        <span>已完成</span>
      </div>
      <dl class="review-counts">
        <div
          v-for="entry in totals"
          :key="entry.result"
          :class="'count-' + entry.result"
        >
          <dt>{{ entry.label }}</dt>
          <dd>{{ entry.value }} 题</dd>
        </div>
      </dl>
      <div class="recap-actions">
        <button
          type="button"
          class="primary"
          @click="emit('open', review.items[0]!.question.id)"
        >
          查看解析
        </button>
        <RouterLink
          v-if="privateActions"
          class="secondary"
          :to="courseLocation(course, 'analysis')"
        >
          课程学习分析
        </RouterLink>
      </div>
    </section>
  </section>
  <div
    v-if="fullPaper"
    class="quiz-columns"
  >
    <QuizAnswerCard
      :entries="entries"
      :current="current"
      @jump="focusQuestion"
    >
      <div class="review-actions">
        <button
          type="button"
          class="secondary"
          @click="emit('open', '')"
        >
          返回复盘
        </button>
        <RouterLink
          v-if="privateActions"
          class="secondary"
          :to="{ name: 'mistakes' }"
        >
          打开错题本
        </RouterLink>
      </div>
    </QuizAnswerCard>
    <ol class="quiz-questions surface">
      <li
        v-for="(item, index) in review.items"
        :key="item.question.id"
        class="review-item"
      >
        <BasicQuizFeedback
          :item="item"
          :review="review"
          :number="index + 1"
          :selected="item.question.id === question"
          :heading-id="id + '-' + index"
          show-question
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
        </BasicQuizFeedback>
      </li>
    </ol>
  </div>
  <section
    v-else-if="mistakes.length"
    class="surface recap-mistakes"
  >
    <h2>回顾错题</h2>
    <div
      v-for="{ item, number } in mistakes"
      :key="item.question.id"
      class="mistake"
    >
      <span class="mistake-number">{{ String(number).padStart(2, '0') }}</span>
      <div class="mistake-topic">
        <strong>{{ item.topics.map(topic => topic.name).join('、') }}</strong>
        <p>{{ item.question.prompt }}</p>
      </div>
      <button
        type="button"
        class="secondary"
        @click="emit('open', item.question.id)"
      >
        查看原题
      </button>
    </div>
  </section>
</template>

<style scoped src="./quiz-paper.css" />
<style scoped>
.quiz-recap { width:100%; }
.recap-title,.recap-actions,.review-counts,.review-actions { display:flex; flex-wrap:wrap; gap:8px 16px; align-items:center; }
.recap-title h2,.recap-mistakes h2 { margin:0; }
.recap-title span { color:var(--muted); font-size:13px; }
.recap-actions { margin-top:16px; }
.review-counts { margin:8px 0 0; color:var(--muted); font-size:14px; }
.review-counts div { display:flex; gap:4px; align-items:baseline; }
.review-counts dd { margin:0; font-weight:650; font-variant-numeric:tabular-nums; }
.count-correct { color:#176447; }
.count-incorrect { color:#a53435; }
.count-self { color:#81531c; }
.review-actions { margin-top:16px; }
.review-actions button,.review-actions a { padding:6px 9px; font-size:14px; }
.recap-mistakes { margin-bottom:18px; }
.mistake { display:flex; flex-wrap:wrap; align-items:center; gap:10px 16px; padding:14px 0; }
.mistake + .mistake { border-top:1px solid var(--line); }
.mistake-number { align-self:start; color:var(--accent); font-weight:650; font-variant-numeric:tabular-nums; }
.mistake-topic { flex:1 1 150px; min-width:0; }
.mistake-topic p { margin:4px 0 0; color:var(--muted); white-space:pre-wrap; }
</style>
