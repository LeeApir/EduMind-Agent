<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted } from 'vue';
import type { DemoLesson } from '../api/demoCourses';
import { atCue, bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom } from '../lessons/registry';
import LessonClassroom from './LessonClassroom.vue';
import LessonTabs, { type LessonView } from './LessonTabs.vue';
import CoursePresentation from './CoursePresentation.vue';
import DemoQuestions from './DemoQuestions.vue';
import WorkspaceState from './WorkspaceState.vue';

const CourseClassroomPlayer = defineAsyncComponent(() => import('./CourseClassroomPlayer.vue'));
const props = defineProps<{ demo: DemoLesson; owner: string; resume: boolean; view: LessonView | 'outline' }>();
const emit = defineEmits<{ home: []; learn: []; view: [view: LessonView] }>();
const lesson = computed(() => props.demo.scenes.length === 1 ? bindClassroom(props.demo.scenes[0]!.scene) : undefined);
const compact = computed(() => lesson.value?.kind === 'stack' && props.view !== 'outline');
const head = computed(() => props.demo.item.topic === 'head' && props.view !== 'outline');
const visuals = computed(() => props.demo.scenes.filter(entry => entry.scene.blocks.some(block => block.kind === 'visualization')));
const initialIndex = props.resume ? Math.max(0, bookmarkIndex(readBookmark(props.owner), props.demo.item.course_id)) : 0;

onMounted(() => {
  if (!lesson.value || props.view === 'outline') {
    saveBookmark(props.owner, { course: props.demo.item.course_id, demo: props.demo.item.topic });
  }
});
function remember(index: number) {
  if (lesson.value) saveBookmark(props.owner, { ...atCue(lesson.value.plan, index), demo: props.demo.item.topic });
}
</script>

<template>
  <main :class="head ? 'head-course' : compact ? undefined : 'page-view course-workspace'">
    <button
      v-if="!compact && !head"
      class="secondary"
      type="button"
      @click="emit('home')"
    >
      ← 我的学习
    </button>
    <template v-if="!compact && !head">
      <h1 :title="demo.item.title">{{ demo.item.title }}</h1>
      <p class="page-lead">
        课程 · v{{ demo.item.version }}
      </p>
    </template>
    <section
      v-if="view === 'outline'"
      class="surface"
      aria-label="课程大纲"
    >
      <h2>课程大纲</h2>
      <ol>
        <li
          v-for="entry in demo.scenes"
          :key="entry.scene.scene_id"
        >
          {{ entry.title }}
        </li>
      </ol>
      <button
        class="primary"
        type="button"
        @click="emit('learn')"
      >
        进入课堂
      </button>
    </section>
    <LessonClassroom
      v-else-if="lesson"
      :lesson="lesson"
      :view="view"
      :initial-index="initialIndex"
      :compact-title="compact ? demo.item.title : undefined"
      @home="emit('home')"
      @position="remember"
      @view="emit('view', $event)"
    >
      <template #practice>
        <DemoQuestions :questions="demo.scenes[0]!.questions" />
      </template>
    </LessonClassroom>
    <template v-else>
      <div :class="{ 'head-topbar': head }">
        <template v-if="head">
          <button
            type="button"
            aria-label="返回我的学习"
            title="返回我的学习"
            @click="emit('home')"
          >
            ←
          </button>
          <h1 :title="demo.item.title">{{ demo.item.title }}</h1>
        </template>
        <LessonTabs
          :compact="head"
          :view="view"
          @select="emit('view', $event)"
        />
      </div>
      <section
        v-if="view === 'classroom'"
        aria-label="课堂"
      >
        <CourseClassroomPlayer v-if="head && demo.item.version === 2" />
        <template v-else-if="visuals.length">
          <section
            v-for="entry in visuals"
            :key="entry.scene.scene_id"
            class="surface"
            :aria-label="entry.title"
          >
            <h2>{{ entry.title }}</h2>
            <CoursePresentation :scene="entry.scene" />
          </section>
        </template>
        <WorkspaceState
          v-else
          kind="empty"
          detail="这门课可以在讲解详解和随堂练习中学习。"
        />
      </section>
      <DemoQuestions
        v-else-if="view === 'practice'"
        :questions="demo.scenes.flatMap(entry => entry.questions)"
      />
      <section
        v-else
        aria-label="讲解详解"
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
              class="code-reading"
              open
            >
              <summary>查看 C 代码</summary>
              <pre tabindex="0"><code>{{ block.source }}</code></pre>
            </details>
          </template>
          <CoursePresentation
            v-if="head && visuals.includes(entry)"
            :scene="entry.scene"
          />
        </section>
      </section>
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
  margin:0;
  flex:1 1 10rem;
  min-width:0;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
  padding-left:16px;
  border-left: 1px solid var(--line);
  font: 650 17px/1.4 system-ui, sans-serif;
}
.head-course > section { margin: 12px 16px; }
@media (max-width: 850px) {
  .head-topbar { flex-wrap: wrap; gap: 0 10px; padding: 6px 12px 0; }
  .head-course > section { margin: 8px; }
  .head-course:has(.course-classroom-player) {
    display: flex;
    flex-direction: column;
    height: calc(100dvh - 46px); /* The mobile workspace menu occupies the first row. */
    min-height: 360px;
    background: white;
  }
  .head-topbar { flex-shrink: 0; }
  .head-course > section[aria-label="课堂"] { flex: 1; min-height: 0; }
  .head-course :deep(.course-classroom-player) { height: 100%; }
}
</style>
