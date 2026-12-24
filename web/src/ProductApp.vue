<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { CatalogRequestError, ensureCatalogSession, loadRuntimeScope, readCatalogIdentity } from "./api/catalog";
import WorkspaceShell from "./components/WorkspaceShell.vue";
import WorkspaceState from "./components/WorkspaceState.vue";
import { FreeCourseError, readStored, writeStored, type Course } from "./api/freeCourses";
import { readAccessibleCourse, testCourseReview, type DemoLesson, type GeneratedDemoLesson } from "./api/demoCourses";
import { readClassroomProgress, type ClassroomProgress } from './api/courseGenerationJobs';
import { useRoute, useRouter } from 'vue-router';
import { courseLocation } from './router';
import type { LessonView } from './components/LessonTabs.vue';
import { saveBookmark } from './lessons/bookmark';
import { watchSnapshotReconnect } from './lessons/courseSnapshots';
import CourseOutline from "./components/CourseOutline.vue";
const ProgressiveClassroom = defineAsyncComponent(() => import('./components/ProgressiveClassroom.vue'));
import DemoCourse from "./components/DemoCourse.vue";
import CourseWorkspace from "./components/CourseWorkspace.vue";
import LearningHome from "./components/LearningHome.vue";
import ModelSettings from './components/ModelSettings.vue';
import LearningHistory from './components/LearningHistory.vue';
import ProfileMastery from './components/ProfileMastery.vue';
import GraphPaths from './components/GraphPaths.vue';
import CatalogPage from "./components/CatalogPage.vue";
import TestCourseCatalog from './components/TestCourseCatalog.vue';

const DynamicApp = defineAsyncComponent(() => import("./App.vue"));
const CourseClassroomPlayer = defineAsyncComponent(() => import('./components/CourseClassroomPlayer.vue'));
const route = useRoute();
const router = useRouter();
const page = computed(() => String(route.name ?? 'learning'));
const outlinePage = computed(() => page.value === 'outline');
const courseId = computed(() => typeof route.params.courseId === 'string' ? route.params.courseId : '');
const lessonView = computed(() => (route.params.view ?? 'classroom') as LessonView);
const opened = ref(new Set(['learning']));
watch(page, value => opened.value.add(value), { immediate: true });

const owner = ref('');
const mode = ref<'' | 'catalog_only' | 'dynamic'>('');
const courseGenerationAvailable = ref(false);
const proceduralSkillAvailable = ref(false);
const testCourseCatalog = ref(false);
const error = ref('');
const goalSuggestion = ref('');
const settingsReturn = ref('/');
const catalogCourseActive = ref(false);
const legacyCourseActive = ref(false);
const settings = computed(() => page.value === 'connections' || page.value === 'preferences');

function navigate(name: string) {
  if (!settings.value && ['connections','preferences'].includes(name)) {
    settingsReturn.value = route.fullPath;
    if (owner.value) writeStored(`edumind:settings:return:${owner.value}`, settingsReturn.value);
  }
  void router.push({ name });
}
function suggestGoal(value: string) { goalSuggestion.value = value; navigate('learning'); }
async function load() {
  error.value = '';
  try {
    const runtime = await loadRuntimeScope();
    owner.value = (await ensureCatalogSession()).owner;
    const returnPath = readStored<string>(`edumind:settings:return:${owner.value}`);
    if (typeof returnPath === 'string' && returnPath.startsWith('/') && !returnPath.startsWith('//')
      && !['connections', 'preferences', 'not-found'].includes(String(router.resolve(returnPath).name))) {
      settingsReturn.value = returnPath;
    }
    courseGenerationAvailable.value = runtime.courseGenerationAvailable;
    proceduralSkillAvailable.value = runtime.proceduralSkillAvailable;
    testCourseCatalog.value = runtime.testCourseCatalog;
    mode.value = runtime.mode;
  } catch { error.value = '无法读取课程入口，请重试。'; }
}
let stopReconnect: (() => void) | undefined;
const reconnectSignal = new AbortController();
onMounted(() => {
  void load();
  stopReconnect = watchSnapshotReconnect(() => {
    if (!courseId.value) return;
    void readCatalogIdentity(AbortSignal.any([reconnectSignal.signal, AbortSignal.timeout(15000)]))
      .then(session => { if (!reconnectSignal.signal.aborted) owner.value = session.owner; })
      .catch(cause => {
        if (!reconnectSignal.signal.aborted && cause instanceof CatalogRequestError
          && [401, 403].includes(cause.status)) owner.value = '';
      });
  });
});
onBeforeUnmount(() => { reconnectSignal.abort(); stopReconnect?.(); });

type Selection = { version: number; scene: string };
type Entry = { id: string; operation?: string; resume?: boolean; autoEnter?: boolean; historical?: Selection };
let pendingEntry: Entry | undefined;
const selectedCourse = ref('');
const selectedOperation = ref('');
const selectedVersion = ref(1);
const resumeCue = ref(false);
const autoEnter = ref(false);
const selection = ref<Selection>();
const access = ref<{ course: Course } | { demo: DemoLesson } | { sharedClassroom: GeneratedDemoLesson } | { generation: ClassroomProgress }>();
const owned = computed(() => access.value && 'course' in access.value ? access.value.course : undefined);
const sharedClassroom = computed(() => access.value && 'sharedClassroom' in access.value ? access.value.sharedClassroom : undefined);
const generatedClassroom = computed(() => owned.value?.om_classroom ?? sharedClassroom.value?.om_classroom);
const shared = computed(() => access.value && 'demo' in access.value ? access.value.demo : undefined);
const generation = computed(() => access.value && 'generation' in access.value ? access.value.generation : undefined);
const failure = ref<'error' | 'forbidden' | 'upgrade' | ''>('');
const retry = ref(0);

function enter(id: string, view?: 'outline' | LessonView, intent: Omit<Entry, 'id'> = {}) {
  const entry = { id, ...intent };
  pendingEntry = entry;
  void router.push(courseLocation(id, view)).finally(() => {
    if (pendingEntry === entry) pendingEntry = undefined;
  });
}
function openCourse(id: string, operation = '') { enter(id, undefined, { operation, autoEnter: true }); }
function openClassroom(id: string, operation = '', resume = false) { enter(id, undefined, { operation, resume }); }
function manageCourse(id: string, operation: string) {
  if (id === courseId.value) {
    setOperation(operation);
    autoEnter.value = false;
  }
  enter(id, 'outline', { operation });
}
function restoreAt(id: string, version: number, scene: string, operation: string) {
  enter(id, 'reading', { operation, historical: { version, scene } });
}
function position(version: number) { selectedVersion.value = version; }
function setOperation(id: string) {
  selectedOperation.value = id;
  if (id && courseId.value && owner.value) writeStored(`edumind:free:operation:${owner.value}:${courseId.value}`, id);
}
function learn(version: number, scene: string) {
  selection.value = { version, scene };
  autoEnter.value = false;
  void router.push(courseLocation(courseId.value, 'classroom'));
}
function selectView(view: LessonView) { void router.push(courseLocation(courseId.value, view)); }

watch([courseId, mode, retry, outlinePage, owner], async ([id, runtime, , , learner], [oldId, oldMode], onCleanup) => {
  access.value = undefined;
  failure.value = '';
  if (!id || !runtime) return;
  if (!learner) { failure.value = 'forbidden'; return; }
  const intent = pendingEntry?.id === id ? pendingEntry : undefined;
  pendingEntry = undefined;
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  const { signal } = controller;
  if (id !== oldId || runtime !== oldMode || intent) {
    resumeCue.value = Boolean(intent?.resume);
    autoEnter.value = Boolean(intent?.autoEnter);
    selection.value = intent?.historical;
    selectedCourse.value = id;
    position(1);
    setOperation(intent?.operation || readStored<string>(`edumind:free:operation:${owner.value}:${id}`) || '');
  }
  try {
    const progress = await readClassroomProgress(id, signal).catch(error => {
      if (error instanceof FreeCourseError && [404, 422].includes(error.status)) return undefined;
      throw error;
    });
    if (signal.aborted) return;
    if (progress && !(progress.job.status === 'succeeded' && (!progress.job.progress?.scenes.length || progress.classroom?.scene))) {
      if (page.value !== 'course' || lessonView.value === 'practice') {
        await router.replace(courseLocation(id, 'classroom'));
        if (signal.aborted) return;
      }
      access.value = { generation: progress };
      return;
    }
    const result = await readAccessibleCourse(id, signal);
    if (signal.aborted) return;
    if (result.course) {
      const { head } = result.course;
      const saved = intent?.resume ? readStored<Selection>(`edumind:free:reading:${owner.value}:${id}`) : null;
      const remembered = saved && head?.version === saved.version
        ? head.scenes.find(scene => scene.scene_id === saved.scene && scene.scene_version_id)
        : undefined;
      const available = remembered ?? head?.scenes.find(scene => scene.scene_version_id);
      if (!selection.value && head && available) {
        selection.value = { version: head.version, scene: available.scene_id };
      }
      if (selection.value) position(selection.value.version);
      access.value = { course: result.course };
    } else if (result.demo) {
      position(result.demo.item.version);
      access.value = { demo: result.demo };
    } else if (result.sharedClassroom) {
      position(result.sharedClassroom.item.version);
      access.value = { sharedClassroom: result.sharedClassroom };
    }
  } catch (cause) {
    if (!signal.aborted) {
      failure.value = cause instanceof FreeCourseError && cause.code === 'CLIENT_UPGRADE_REQUIRED'
        ? 'upgrade' : cause instanceof FreeCourseError && [401,403,404,422].includes(cause.status)
          ? 'forbidden' : 'error';
    }
  }
}, { immediate: true });

watch([access, page, lessonView], () => {
  if (!access.value || !courseId.value || generation.value) return;
  if (generatedClassroom.value) {
    if (page.value === 'course' && lessonView.value === 'classroom') {
      if (owned.value) saveBookmark(owner.value, { course: courseId.value });
    } else {
      void router.replace(courseLocation(courseId.value, 'classroom'));
    }
  } else if (page.value === 'course-entry' || (page.value === 'course' && owned.value && !selection.value)) {
    void router.replace(courseLocation(courseId.value, shared.value || selection.value ? 'classroom' : 'outline'));
  }
});
</script>

<template>
  <WorkspaceShell
    :page="courseId ? (shared || sharedClassroom ? 'catalog' : 'learning') : page"
    :focus-key="courseId ? courseId + (page === 'outline' ? ':outline' : '') : page"
    :dynamic="mode === 'dynamic'"
    :test-course-catalog="testCourseCatalog"
    :compact-lesson="page === 'course' && (Boolean(generatedClassroom || generation) || ['stack', 'head'].includes(shared?.item.topic ?? ''))"
    :course-active="Boolean(courseId)
      || (page === 'catalog' && catalogCourseActive)
      || (page === 'legacy' && legacyCourseActive)"
    @navigate="navigate"
  >
    <WorkspaceState
      v-if="!mode"
      :kind="error ? 'error' : 'loading'"
      :detail="error || '正在读取课程入口。'"
      :retry="Boolean(error)"
      @retry="load"
    />
    <template v-else>
      <section v-show="settings">
        <ModelSettings
          v-if="opened.has('connections') || opened.has('preferences')"
          :active="settings"
          :initial-panel="page === 'preferences' ? 'preferences' : 'overview'"
          :course-id="selectedCourse"
          :operation-id="selectedOperation"
          @preferences="navigate('preferences')"
          @models="navigate('connections')"
          @close="router.push(settingsReturn)"
        />
      </section>
      <section v-show="page === 'learning'">
        <LearningHome
          :active="page === 'learning'"
          :mode="mode"
          :course-generation-available="courseGenerationAvailable"
          :procedural-skill-available="proceduralSkillAvailable"
          :test-course-catalog="testCourseCatalog"
          :suggested-goal="goalSuggestion"
          @clear-suggestion="goalSuggestion = ''"
          @open="openCourse"
          @classroom="openClassroom"
          @manage="manageCourse"
          @catalog="navigate('catalog')"
          @history="navigate('history')"
          @generation-job="id => enter(id, 'classroom')"
        />
      </section>
      <template v-if="courseId">
        <WorkspaceState
          v-if="failure"
          :kind="failure === 'upgrade' ? 'error' : failure"
          :detail="failure === 'upgrade' ? '请重新打开页面以更新课堂。'
            : failure === 'forbidden' ? '课程不存在，或当前身份无权访问。' : '暂时无法读取此课程，请重试。'"
          :retry="failure === 'error'"
          @retry="retry++"
        />
        <WorkspaceState
          v-else-if="!access || page === 'course-entry'"
          kind="loading"
          detail="正在读取课程。"
        />
        <ProgressiveClassroom
          v-else-if="generation && page === 'course'"
          :key="owner + ':' + courseId + ':' + generation.job.job_id"
          :initial="generation"
          :reading="lessonView === 'reading'"
          :owner="owner"
          @view="selectView"
          @home="navigate('learning')"
        />
        <main
          v-else-if="generatedClassroom && page === 'course' && lessonView === 'classroom'"
          :key="courseId"
          class="generated-course"
        >
          <header class="generated-course-header">
            <button
              class="secondary"
              type="button"
              :aria-label="sharedClassroom ? '返回测试课程目录' : '返回我的学习'"
              @click="navigate(sharedClassroom ? 'catalog' : 'learning')"
            >
              ←
            </button>
            <h1>{{ generatedClassroom.title }}</h1>
            <p v-if="sharedClassroom">
              {{ testCourseReview(sharedClassroom.item.review) }}
            </p>
          </header>
          <CourseClassroomPlayer :artifact="generatedClassroom" />
        </main>
        <CourseOutline
          v-else-if="page === 'outline' && owned && !generatedClassroom"
          :key="courseId"
          :course-id="courseId"
          :operation-id="selectedOperation"
          :auto-enter="autoEnter"
          :mode="mode"
          @learn="learn"
          @back="navigate('learning')"
        />
        <CourseWorkspace
          v-else-if="page === 'course' && owned && selection"
          :key="courseId"
          :mode="mode"
          :course-id="courseId"
          :resume-cue="resumeCue"
          :restore-reading="resumeCue"
          :initial-version="selection.version"
          :initial-scene="selection.scene"
          :operation-id="selectedOperation"
          :view="lessonView"
          @view="selectView"
          @outline="manageCourse(courseId, selectedOperation)"
          @home="navigate('learning')"
          @position="position"
          @operation="setOperation"
        />
        <DemoCourse
          v-else-if="shared"
          :key="courseId"
          :demo="shared"
          :owner="owner"
          :resume="resumeCue"
          :view="page === 'outline' ? 'outline' : lessonView"
          @view="selectView"
          @home="navigate('learning')"
          @learn="selectView('classroom')"
        />
      </template>
      <LearningHistory
        v-if="page === 'history'"
        :test-course-catalog="testCourseCatalog"
        @restore="restoreAt"
        @manage="manageCourse"
        @classroom="openClassroom"
        @catalog="navigate('catalog')"
      />
      <ProfileMastery
        v-if="page === 'profile'"
        :course-id="selectedCourse"
      />
      <GraphPaths
        v-if="page === 'graph'"
        :course-id="selectedCourse"
        :course-version="selectedVersion"
        :test-course-catalog="testCourseCatalog"
        @goal="suggestGoal"
        @catalog="navigate('catalog')"
      />
      <section v-show="page === 'catalog'">
        <TestCourseCatalog
          v-if="testCourseCatalog && page === 'catalog'"
          @classroom="id => openClassroom(id, '', true)"
        />
        <CatalogPage
          v-if="!testCourseCatalog && opened.has('catalog')"
          @course-active="catalogCourseActive = $event"
        />
      </section>
      <section v-show="page === 'legacy'">
        <DynamicApp
          v-if="opened.has('legacy') && mode === 'dynamic'"
          @course-active="legacyCourseActive = $event"
        />
        <WorkspaceState
          v-else-if="page === 'legacy'"
          kind="forbidden"
          detail="当前模式未开放原学习入口。"
        />
      </section>
      <WorkspaceState
        v-if="page === 'not-found'"
        kind="unknown"
        heading="页面不存在"
        detail="请从学习首页或侧栏进入。"
      />
    </template>
  </WorkspaceShell>
</template>

<style scoped>
.generated-course-header {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 60px;
  padding: 0 12px;
}

.generated-course-header h1 {
  margin: 0;
  font-size: 1.125rem;
  overflow-wrap: anywhere;
}
</style>
