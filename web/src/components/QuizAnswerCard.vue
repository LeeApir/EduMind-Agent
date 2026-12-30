<script setup lang="ts">
import { ref, useId } from 'vue';
import type { QuizFeedback } from '../api/basicQuiz';

defineProps<{
  entries: { id: string; answered?: boolean; result?: QuizFeedback['result'] }[];
  completed?: number;
  current?: string | null;
}>();
const emit = defineEmits<{ jump: [question: string, index: number] }>();
const outcomes = {
  correct: { label: '答对', icon: '✓' },
  incorrect: { label: '答错', icon: '✗' },
  self: { label: '待自评', icon: '·' },
  blank: { label: '未答', icon: '–' },
};
const expanded = ref(false);
const id = useId();
</script>

<template>
  <aside
    class="quiz-card surface"
    aria-label="答题卡"
  >
    <div class="quiz-card-header">
      <h2>答题卡</h2>
      <span>{{ entries.length }} 题</span>
    </div>
    <button
      type="button"
      class="secondary quiz-toggle"
      :aria-expanded="expanded"
      :aria-controls="id"
      @click="expanded = !expanded"
    >
      答题卡 {{ completed === undefined ? entries.length + ' 题' : completed + ' / ' + entries.length }}
      <span aria-hidden="true">{{ expanded ? '▾' : '▸' }}</span>
    </button>
    <nav
      :id="id"
      class="quiz-index"
      :class="{ 'is-expanded': expanded }"
      aria-label="题号"
    >
      <button
        v-for="(item, index) in entries"
        :key="item.id"
        type="button"
        class="secondary"
        :class="item.result ? 'is-' + item.result : { 'is-answered': item.answered }"
        :aria-label="'第 ' + (index + 1) + ' 题，' + (item.result ? outcomes[item.result].label : item.answered ? '已作答' : '未作答')"
        :aria-current="current === item.id ? 'true' : undefined"
        @click="emit('jump', item.id, index)"
      >
        {{ index + 1 }}
        <small
          v-if="item.result"
          aria-hidden="true"
        >{{ outcomes[item.result].icon }}</small>
      </button>
    </nav>
    <div
      v-if="completed !== undefined"
      class="quiz-progress"
      :class="{ 'is-expanded': expanded }"
    >
      <p role="status">
        <span>作答进度</span>
        <strong>{{ completed }} / {{ entries.length }}</strong>
      </p>
      <progress
        aria-label="已作答题数"
        :max="entries.length"
        :value="completed"
      />
    </div>
    <slot />
  </aside>
</template>

<style scoped>
.quiz-card {
  display:flex;
  flex-direction:column;
  grid-column:2;
  grid-row:1;
  position:sticky;
  top:20px;
  max-height:calc(100dvh - 40px);
  padding:19px;
  overflow:auto;
}
.quiz-card-header,.quiz-progress p { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.quiz-card-header { margin-bottom:12px; }
.quiz-card-header h2 { margin:0; font:700 17px/1.5 system-ui,sans-serif; }
.quiz-card-header span,.quiz-progress { color:var(--muted); font-size:13px; }
.quiz-index { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; overflow:auto; min-height:min(54px, 100%); padding:3px; margin:-3px; }
.quiz-card .quiz-index button { min-height:40px; padding:3px; background:#fafbfe; font-size:14px; font-weight:650; font-variant-numeric:tabular-nums; }
.quiz-card .quiz-index button:is(:hover,.is-answered) { color:var(--accent); background:var(--accent-soft); border-color:#cad3fa; }
.quiz-card .quiz-index .is-correct { color:#176447; background:#eaf5ef; border-color:#c9e3d5; }
.quiz-card .quiz-index .is-incorrect { color:#a53435; background:#fff1ee; border-color:#f1d2cd; }
.quiz-card .quiz-index .is-self { color:#81531c; background:#fff6e8; border-color:#eadbc4; }
.quiz-card .quiz-index .is-blank { color:var(--muted); }
.quiz-index small { margin-inline-start:2px; font-size:10px; }
.quiz-card .quiz-index [aria-current=true] { outline:2px solid var(--accent); outline-offset:1px; }
.quiz-progress p { margin:15px 0 7px; }
.quiz-progress progress { display:block; width:100%; height:7px; margin:0 0 14px; border:0; border-radius:7px; appearance:none; color:var(--accent); background:#edf0f6; }
.quiz-progress progress::-webkit-progress-bar { background:#edf0f6; border-radius:7px; }
.quiz-progress progress::-webkit-progress-value { background:var(--accent); border-radius:7px; }
.quiz-progress progress::-moz-progress-bar { background:var(--accent); border-radius:7px; }
.quiz-card .quiz-toggle { display:none; }
@media (max-width:720px) {
  .quiz-card { grid-area:auto; position:static; max-height:none; padding:15px; overflow:visible; }
  .quiz-card-header,.quiz-index:not(.is-expanded),.quiz-progress:not(.is-expanded) { display:none; }
  .quiz-card .quiz-toggle { display:flex; justify-content:space-between; width:100%; }
  .quiz-index { margin:8px 0 0; max-height:none; overflow:visible; }
}
</style>
