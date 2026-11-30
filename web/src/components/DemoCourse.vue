<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue';
import { readDemoCourse, type DemoLesson } from '../api/demoCourses';
import { atCue, bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom } from '../lessons/registry';
import LessonClassroom from './LessonClassroom.vue';
import LessonTabs, { type LessonView } from './LessonTabs.vue';
import CoursePresentation from './CoursePresentation.vue';
import DemoQuestions from './DemoQuestions.vue';
import WorkspaceState from './WorkspaceState.vue';

const HeadInsertionPreview = defineAsyncComponent(() => import('./HeadInsertionPreview.vue'));

const props = defineProps<{ topic: string; owner: string; resume: boolean }>();
const emit = defineEmits<{ home: [] }>();
const demo = ref<DemoLesson>();
const loading = ref(true);
const failed = ref(false);
const initialIndex = ref(0);
const lesson = computed(() => demo.value?.scenes.length === 1 ? bindClassroom(demo.value.scenes[0]!.scene) : undefined);
const compact = computed(() => props.topic === 'stack' && lesson.value?.kind === 'stack');
const splitViews = computed(() => demo.value?.item.topic === 'head');
const view = ref<LessonView>('classroom');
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
  <main :class="compact ? undefined : 'page-view course-workspace'">
    <button
      v-if="!compact"
      class="secondary"
      type="button"
      @click="emit('home')"
    >
      ← 我的学习
    </button>
    <WorkspaceState
      v-if="loading"
      kind="loading"
      detail="正在读取课程。"
    />
    <WorkspaceState
      v-else-if="failed || !demo"
      kind="error"
      detail="这门课程暂时无法读取。"
      retry
      @retry="load"
    />
    <template v-else>
      <template v-if="!compact">
        <h1>{{ demo.item.title }}</h1>
        <p class="page-lead">
          课程 · v{{ demo.item.version }}
        </p>
      </template>
      <LessonClassroom
        v-if="lesson"
        :lesson="lesson"
        :initial-index="initialIndex"
        :compact-title="compact ? demo.item.title : undefined"
        @home="emit('home')"
        @position="remember"
      >
        <template #practice>
          <DemoQuestions :questions="demo.scenes[0]!.questions" />
        </template>
      </LessonClassroom>
      <template v-else>
        <LessonTabs
          v-if="splitViews"
          :view="view"
          @select="view = $event"
        />
        <section
          v-if="splitViews && view === 'classroom'"
          aria-label="课堂"
        >
          <HeadInsertionPreview v-if="demo.item.version === 2" />
        </section>
        <DemoQuestions
          v-else-if="splitViews && view === 'practice'"
          :questions="demo.scenes.flatMap(entry => entry.questions)"
        />
        <section
          v-else
          :aria-label="splitViews ? '讲解详解' : undefined"
        >
          <section
            v-for="entry in demo.scenes"
            :key="entry.scene.scene_id"
            class="surface lesson-sheet"
            :aria-label="entry.title"
          >
            <h2>{{ entry.title }}</h2>
            <template
              v-for="block in entry.scene.blocks"
              :key="block.anchor_id"
            >
              <p
                v-if="block.kind === 'text'"
                class="scene-prose"
              >
                {{ block.markdown }}
              </p>
              <details
                v-else-if="block.kind === 'code'"
                :class="{ 'code-reading': splitViews }"
                :open="splitViews || undefined"
              >
                <summary>查看 C 代码</summary>
                <pre tabindex="0"><code>{{ block.source }}</code></pre>
              </details>
            </template>
            <CoursePresentation
              v-if="entry.scene.blocks.some(block => block.kind === 'visualization')"
              :scene="entry.scene"
            />
            <DemoQuestions
              v-if="!splitViews && entry.questions.length"
              :questions="entry.questions"
            />
          </section>
        </section>
      </template>
    </template>
  </main>
</template>
