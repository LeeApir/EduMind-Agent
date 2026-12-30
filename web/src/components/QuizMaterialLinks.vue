<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { readBasicQuiz, type QuizFeedback, type SubmittedQuiz } from '../api/basicQuiz';
import { FreeCourseError } from '../api/freeCourses';
import { findScene, resolveChapter, sameReview, type MaterialContext } from '../lessons/quizMaterials';

const props = defineProps<{
  topic: QuizFeedback['topics'][number]; context: MaterialContext; review: SubmittedQuiz; question: string;
}>();
const controller = new AbortController();
const chapter = ref<number>();
const checking = ref(false);
const busy = ref(false);
const message = ref('');
const scene = findScene(props.context.classroom, props.topic.scene);

onMounted(async () => {
  if (!props.topic.chapter) return;
  checking.value = true;
  try {
    chapter.value = await resolveChapter(props.context, props.topic);
  } catch (error) {
    if (!controller.signal.aborted && error instanceof FreeCourseError && [401, 403].includes(error.status)) {
      props.context.forbidden();
    }
  } finally {
    checking.value = false;
  }
});
onBeforeUnmount(() => controller.abort());

async function open(reading: boolean) {
  if (busy.value || !scene || (reading && !chapter.value)) return;
  busy.value = true;
  message.value = '';
  try {
    const current = await readBasicQuiz(props.context.course, controller.signal);
    if (controller.signal.aborted) return;
    if (current.state !== 'submitted' || !sameReview(current, props.review)) {
      message.value = '课程版本已变化，无法跳转到原材料。';
      return;
    }
    const item = current.items.find(item => item.question.id === props.question);
    if (!item?.topics.some(topic => topic.scene === props.topic.scene && topic.chapter === props.topic.chapter)) {
      message.value = '课程关联已变化，无法跳转。';
      return;
    }
    props.context.open({ scene: scene.id, chapter: reading ? chapter.value : undefined },
      current.submission, props.question);
  } catch (error) {
    if (controller.signal.aborted) return;
    if (error instanceof FreeCourseError && [401, 403, 404].includes(error.status)) {
      props.context.forbidden();
    } else message.value = '暂时无法核对课程版本，请重试。';
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="material-links">
    <button
      type="button"
      class="secondary"
      :disabled="!scene || busy"
      @click="open(false)"
    >
      回顾课堂
    </button>
    <button
      type="button"
      class="secondary"
      :disabled="!chapter || busy"
      @click="open(true)"
    >
      查看讲义
    </button>
    <small v-if="!scene">原课堂场景不可用</small>
    <small v-else-if="checking">正在核对讲义章节</small>
    <small v-else-if="!chapter">无可用的关联讲义章节</small>
    <p
      v-if="message"
      role="alert"
    >
      {{ message }}
    </p>
  </div>
</template>

<style scoped>
.material-links { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-bottom:12px; }
.material-links small { color:var(--muted); }
</style>
