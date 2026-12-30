<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import type { LessonView } from './LessonTabs.vue';

const props = withDefaults(defineProps<{ view: LessonView; readingAvailable?: boolean; analysisAvailable?: boolean; readingBackLabel?: boolean }>(), { readingAvailable: true, analysisAvailable: false, readingBackLabel: true });
const emit = defineEmits<{ select: [view: LessonView] }>();
const navigation = ref<HTMLElement>();

function revealCurrent() {
  const strip = navigation.value;
  const current = strip?.querySelector('[aria-pressed="true"]');
  if (!strip || !current || strip.scrollWidth <= strip.clientWidth) return;
  const viewport = strip.getBoundingClientRect();
  const button = current.getBoundingClientRect();
  if (button.left < viewport.left) strip.scrollLeft += button.left - viewport.left;
  else if (button.right > viewport.right) strip.scrollLeft += button.right - viewport.right;
}

watch(() => [props.view, props.analysisAvailable], revealCurrent, { flush: 'post' });
onMounted(revealCurrent);

</script>

<template>
  <nav
    ref="navigation"
    class="generated-course-nav"
    aria-label="课程导航"
  >
    <button
      type="button"
      :aria-label="readingBackLabel && view === 'reading' ? '返回课堂' : undefined"
      :aria-pressed="view === 'classroom'"
      @click="emit('select', 'classroom')"
    >
      课堂
    </button>
    <button
      type="button"
      :aria-pressed="view === 'reading'"
      :disabled="readingAvailable === false"
      :title="readingAvailable === false ? '本课暂无课程讲义' : undefined"
      @click="emit('select', 'reading')"
    >
      课程讲义
    </button>
    <button
      type="button"
      :aria-pressed="view === 'practice'"
      @click="emit('select', 'practice')"
    >
      课后练习
    </button>
    <button
      v-if="analysisAvailable"
      type="button"
      :aria-pressed="view === 'analysis'"
      @click="emit('select', 'analysis')"
    >
      学习分析
    </button>
  </nav>
</template>

<style scoped>
.generated-course-nav {
  display:flex;
  align-items:center;
  flex:none;
  max-width:100%;
  min-width:0;
  gap:4px;
  overflow-x:auto;
  overscroll-behavior-inline:contain;
  scrollbar-width:thin;
}
@media (max-width:600px) {
  .generated-course-nav { flex-basis:100%; }
}
.generated-course-nav button {
  border:0; background:transparent; color:var(--ink); padding:8px 12px;
  flex:none; white-space:nowrap; border-bottom:3px solid transparent;
  outline-offset:-2px;
}
.generated-course-nav button[aria-pressed=true] { color:var(--accent); border-color:currentColor; font-weight:600; }
.generated-course-nav button:disabled { color:var(--muted); }
</style>
