<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { readDemoCourse, type DemoLesson } from '../api/demoCourses';
import { atCue, bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom } from '../lessons/registry';
import LessonClassroom from './LessonClassroom.vue';
import CoursePresentation from './CoursePresentation.vue';
import DemoQuestions from './DemoQuestions.vue';
import WorkspaceState from './WorkspaceState.vue';

const props = defineProps<{ topic: string; owner: string; resume: boolean }>();
const emit = defineEmits<{ home: [] }>();
const demo = ref<DemoLesson>();
const loading = ref(true);
const failed = ref(false);
const initialIndex = ref(0);
const lesson = computed(() => demo.value && bindClassroom(demo.value.scene));
let request: AbortController | undefined;

async function load() {
  request?.abort();
  const current = new AbortController();
  request = current;
  loading.value = true;
  failed.value = false;
  try {
    const loaded = await readDemoCourse(props.topic, current.signal);
    if (current.signal.aborted) return;
    const saved = readBookmark(props.owner);
    initialIndex.value = props.resume && saved?.demo === props.topic
      ? Math.max(0, bookmarkIndex(saved, loaded.item.course_id))
      : 0;
    demo.value = loaded;
    if (!lesson.value) saveBookmark(props.owner, { course: loaded.item.course_id, demo: props.topic });
  } catch {
    if (!current.signal.aborted) failed.value = true;
  } finally {
    if (!current.signal.aborted) loading.value = false;
  }
}
function remember(index: number) {
  if (lesson.value) saveBookmark(props.owner, { ...atCue(lesson.value.plan, index), demo: props.topic });
}
onMounted(load);
onBeforeUnmount(() => request?.abort());
</script>

<template>
  <main class="page-view course-workspace">
    <button
      class="secondary"
      type="button"
      @click="emit('home')"
    >
      ← 我的学习
    </button>
    <WorkspaceState
      v-if="loading"
      kind="loading"
      detail="正在读取测试示范课程。"
    />
    <WorkspaceState
      v-else-if="failed || !demo"
      kind="error"
      detail="这门示范课暂时无法读取。"
      retry
      @retry="load"
    />
    <template v-else>
      <h1>{{ demo.item.title }}</h1>
      <p class="page-lead">
        测试示范课程 · v{{ demo.item.version }}
      </p>
      <LessonClassroom
        v-if="lesson"
        :lesson="lesson"
        :initial-index="initialIndex"
        @position="remember"
      >
        <template #practice>
          <DemoQuestions :questions="demo.questions" />
        </template>
      </LessonClassroom>
      <template v-else>
        <section
          class="surface lesson-sheet"
          aria-label="课程讲解"
        >
          <h2>课程讲解</h2>
          <template
            v-for="block in demo.scene.blocks"
            :key="block.anchor_id"
          >
            <p
              v-if="block.kind === 'text'"
              class="scene-prose"
            >
              {{ block.markdown }}
            </p>
          </template>
          <CoursePresentation :scene="demo.scene" />
        </section>
        <DemoQuestions :questions="demo.questions" />
      </template>
    </template>
  </main>
</template>
