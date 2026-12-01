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
  <main :class="splitViews ? 'head-course' : compact ? undefined : 'page-view course-workspace'">
    <button
      v-if="!compact && !splitViews"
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
      <template v-if="!compact && !splitViews">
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
        <header
          v-if="splitViews"
          class="head-topbar"
        >
          <button
            type="button"
            aria-label="返回我的学习"
            title="返回我的学习"
            @click="emit('home')"
          >
            ←
          </button>
          <h1>{{ demo.item.title }}</h1>
          <LessonTabs
            compact
            :view="view"
            @select="view = $event"
          />
        </header>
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

<style scoped>
.head-topbar {
  min-height: 56px;
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 0 24px;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
}
.head-topbar > button {
  width: 40px;
  height: 40px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink);
  font: 24px system-ui;
  cursor: pointer;
}
.head-topbar > button:hover { background: var(--canvas); }
.head-topbar h1 {
  margin: 0;
  padding-left: 16px;
  border-left: 1px solid var(--line);
  font: 650 17px/1.4 system-ui, sans-serif;
}
.head-course > section { margin: 12px 16px; }
@media (max-width: 850px) {
  .head-topbar { flex-wrap: wrap; gap: 0 10px; padding: 6px 12px 0; }
  .head-course > section { margin: 8px; }
  .head-course:has(.om-classroom) {
    display: flex;
    flex-direction: column;
    height: calc(100dvh - 46px); /* The mobile workspace menu occupies the first row. */
    min-height: 360px;
    background: white;
  }
  .head-topbar { flex-shrink: 0; }
  .head-course > section[aria-label="课堂"] { flex: 1; min-height: 0; }
  .head-course :deep(.om-classroom) { height: 100%; }
}
</style>
