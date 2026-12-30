<script lang="ts">
export type LessonView = 'classroom' | 'reading' | 'practice' | 'analysis';
</script>

<script setup lang="ts">
import GeneratedCourseNav from './GeneratedCourseNav.vue';

defineProps<{ view: LessonView; compact?: boolean }>();
const emit = defineEmits<{ select: [view: LessonView] }>();
</script>

<template>
  <GeneratedCourseNav
    class="lesson-tabs"
    :class="{ 'lesson-tabs--compact': compact }"
    :view="view"
    :reading-back-label="false"
    @select="emit('select', $event)"
  />
</template>

<style scoped>
.lesson-tabs { margin-bottom:16px; border-bottom:1px solid var(--line); }
.lesson-tabs--compact { margin:0 0 0 auto; border:0; }
@media (max-width:600px) {
  .lesson-tabs--compact { margin-left:0; }
}
</style>
