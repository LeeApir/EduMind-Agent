<script lang="ts">
export type LessonView = 'classroom' | 'reading' | 'practice';
</script>

<script setup lang="ts">
defineProps<{ view: LessonView; compact?: boolean }>();
const emit = defineEmits<{ select: [view: LessonView] }>();
const views = {
  classroom: '课堂',
  reading: '讲解详解',
  practice: '随堂练习',
} as const;
</script>

<template>
  <nav
    class="bs-tabs"
    :class="{ 'bs-tabs--compact': compact }"
    aria-label="课程视图"
  >
    <button
      v-for="(label, name) in views"
      :key="name"
      type="button"
      :aria-pressed="view === name"
      @click="emit('select', name)"
    >
      {{ label }}
    </button>
  </nav>
</template>

<style scoped>
.bs-tabs { display:flex; gap:4px; margin-bottom:16px; border-bottom:1px solid #d6e0ea; }
.bs-tabs button { border:0; background:transparent; padding:10px 16px; border-bottom:3px solid transparent; color:var(--ink); }
.bs-tabs button[aria-pressed=true] { color:var(--blue,var(--accent)); border-color:currentColor; font-weight:bold; }
.bs-tabs--compact { align-self:stretch; margin:0 0 0 auto; gap:12px; border:0; }
.bs-tabs--compact button { padding:10px 18px; color:var(--muted); font-weight:600; }
.bs-tabs--compact button[aria-pressed=true] { color:var(--accent); border-color:var(--focus); font-weight:600; }
@media(max-width:850px) { .bs-tabs--compact { width:100%; margin-left:0; } }
</style>
