<script setup lang="ts">
import type { FollowupSource } from '../api/quizFollowup';
import QuizFollowupPanel from './QuizFollowupPanel.vue';

defineProps<{ source?: FollowupSource }>();
const emit = defineEmits<{ mistake: [] }>();
</script>

<template>
  <QuizFollowupPanel
    v-if="source"
    kind="variant"
    :source="source"
    @mistake="emit('mistake')"
  />
</template>
