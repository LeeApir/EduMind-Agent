<script setup lang="ts">
import { computed, defineAsyncComponent, provide, onBeforeUnmount, onMounted, nextTick, ref, watch } from "vue";
import { localEditions, readLibraryCourse, type PersonalCourse, type SharedCourse } from './api/courseLibrary';
import { loadRuntimeScope } from "./api/catalog";
import { ensureSession, logoutAccount, readSession, SessionError, submitAccount, type AccountCredentials, type Session } from "./api/auth";
import AccountDialog from "./components/AccountDialog.vue";
import WorkspaceShell from "./components/WorkspaceShell.vue";
import WorkspaceState from "./components/WorkspaceState.vue";
import { FreeCourseError, readCourse, readStored, writeStored, type Course } from "./api/freeCourses";
import { listDemoCourses, readTestCourse, testCourseReview, type DemoLesson, type GeneratedDemoLesson } from "./api/demoCourses";
import { readClassroomProgress, type ClassroomProgress } from './api/courseGenerationJobs';
import { useRoute, useRouter } from 'vue-router';
import { courseLocation } from './router';
import type { MaterialTarget } from './lessons/quizMaterials';
import type { LessonView } from './components/LessonTabs.vue';
import { coursePositions, saveBookmark } from './lessons/bookmark';
import { watchSnapshotReconnect } from './lessons/courseSnapshots';
import GeneratedCourseNav from './components/GeneratedCourseNav.vue';
import { mistakeVariantSource, quizFollowupContext } from './api/quizFollowup';
import MistakeBook from './components/MistakeBook.vue';
import QuizFollowupVariant from './components/QuizFollowupVariant.vue';
import GeneratedCoursePractice from './components/GeneratedCoursePractice.vue';
import LearningAnalysis from './components/LearningAnalysis.vue';
import CourseAnalysis from './components/CourseAnalysis.vue';
import type { HistoryTarget } from './api/activityHistory';
import type { CourseIntent } from './api/learningOverview';
import { materialCue, readMaterialVersion, resumeQuery, reviewTarget } from './lessons/analysisNavigation';
import CourseOutline from "./components/CourseOutline.vue";
const ProgressiveClassroom = defineAsyncComponent(() => import('./components/ProgressiveClassroom.vue'));
import DemoCourse from "./components/DemoCourse.vue";
import CourseWorkspace from "./components/CourseWorkspace.vue";
import LearningHome from "./components/LearningHome.vue";
import BasicSettings from './components/BasicSettings.vue';
import { settingsRequest, type General } from './api/accountSettings';
import LearningHistory from './components/LearningHistory.vue';
import GraphPaths from './components/GraphPaths.vue';
import CatalogPage from "./components/CatalogPage.vue";
import TestCourseCatalog from './components/TestCourseCatalog.vue';

const DynamicApp = defineAsyncComponent(() => import("./App.vue"));
const CourseHandout = defineAsyncComponent(() => import('./components/CourseHandout.vue'));
const CourseClassroomPlayer = defineAsyncComponent(() => import('./components/CourseClassroomPlayer.vue'));
const route = useRoute();
const router = useRouter();
const page = computed(() => String(route.name ?? 'learning'));
const outlinePage = computed(() => page.value === 'outline');
const courseId = computed(() => typeof route.params.courseId === 'string' ? route.params.courseId : '');
const lessonView = computed(() => (route.params.view ?? 'classroom') as LessonView);
const opened = ref(new Set(['learning']));
const analysisView = computed(() => route.params.view === 'history' ? 'history'
  : route.params.view === 'profile' ? 'profile' : 'overview');
const requestedCue = computed(() => materialCue(route.query, lessonView.value));
const targetCue = ref<ReturnType<typeof materialCue>>();
const checkingCue = ref(false);
const cueUnavailable = ref(false);
const sharedCue = computed(() => {
  const { release, course_version: version, anchor } = route.query;
  if (!['release', 'course_version', 'anchor'].some(key => key in route.query)) return;
  const valid = typeof release === 'string' && /^[a-f0-9-]{36}$/.test(release)
    && (version === undefined || typeof version === 'string' && version.length > 0)
    && (anchor === undefined || typeof anchor === 'string' && anchor.length > 0);
  return valid
    ? { release, version: typeof version === 'string' ? version : undefined,
      anchor: typeof anchor === 'string' ? anchor : undefined } : { release: '' };
});
const LocalEdition = defineAsyncComponent(() => import('./components/LocalEdition.vue'));
const localRelease = computed(() => localEditions && page.value === 'catalog'
  && sharedCue.value?.anchor === 'local-om' && sharedCue.value.version === '1'
  ? sharedCue.value.release : '');
const jumpError = ref('');
watch(page, () => { jumpError.value = ''; });
watch([page, localRelease], ([value, edition]) => {
  if (!edition) opened.value.add(value);
}, { immediate: true });

const session = ref<Session>();
const owner = computed(() => session.value?.owner ?? '');
const signedIn = computed(() => session.value?.guest === false);
const epoch = ref(0);
const sessionReady = ref(false);
watch([requestedCue, courseId, owner, sessionReady], async ([cue, id, learner, ready], _, cleanup) => {
  targetCue.value = undefined;
  checkingCue.value = false;
  cueUnavailable.value = false;
  if (!cue || !id || !learner || !ready || !signedIn.value) return;
  const controller = new AbortController();
  cleanup(() => controller.abort());
  checkingCue.value = true;
  try {
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
    const version = await readMaterialVersion(id, cue.locator.kind, signal);
    if (controller.signal.aborted) return;
    if (version === cue.version) targetCue.value = cue;
    else cueUnavailable.value = true;
  } catch {
    if (!controller.signal.aborted) cueUnavailable.value = true;
  } finally {
    if (!controller.signal.aborted) checkingCue.value = false;
  }
});
const checking = ref(false);
const working = ref(false);
const logoutPending = ref(false);
const accountDialog = ref('');
const accountDetails = ref(false);
const accountError = ref('');
const transitionDraft = ref('');
let expiry: ReturnType<typeof setTimeout> | undefined;
let channel: BroadcastChannel | undefined;
let inspection = 0;
let disposed = false;
let firstLoad = true;
const authEvent = 'edumind:session-changed';
const previousAccountKey = 'edumind:has-signed-in';
function hadAccount() {
  try { return localStorage.getItem(previousAccountKey) === 'yes'; }
  catch { return false; }
}
function markAccount(present: boolean) {
  try {
    if (present) localStorage.setItem(previousAccountKey, 'yes');
    else localStorage.removeItem(previousAccountKey);
  } catch { /* Browsers may disable persistent storage. */ }
}
const privatePages = ['mistakes', 'history', 'tests', 'graph', 'legacy', 'learning-analysis'];
const requiresAccount = computed(() => !signedIn.value && privatePages.includes(page.value));

const mode = ref<'' | 'catalog_only' | 'dynamic'>('');
const courseGenerationAvailable = ref(false);
const testCourseCatalog = computed(() => sessionReady.value && signedIn.value && session.value?.testCourseCatalog === true);
const error = ref('');
const goalSuggestion = ref('');
const settingsReturn = ref('/');
const catalogCourseActive = ref(false);
const legacyCourseActive = ref(false);
const settings = computed(() => page.value === 'connections' || page.value === 'preferences');
const homeView = ref<General['home_view']>(null);
const dailyPaused = ref(false);
watch([owner, signedIn, sessionReady], async ([id, authenticated, ready], _, cleanup) => {
  const request = new AbortController();
  cleanup(() => request.abort());
  homeView.value = null;
  dailyPaused.value = false;
  if (!id || !authenticated || !ready || settings.value) return;
  try {
    const { data } = await settingsRequest<General>('/general', { signal: request.signal });
    if (!request.signal.aborted) homeView.value = data.home_view;
  } catch { /* The runtime remains authoritative when settings cannot be read. */ }
});
async function settingsUpdated(general?: General, paused?: boolean) {
  const learner = owner.value;
  if (general) homeView.value = general.home_view;
  if (paused !== undefined) dailyPaused.value = paused;
  if (general) return;
  const runtime = await loadRuntimeScope().catch(() => undefined);
  if (owner.value === learner && sessionReady.value) {
    courseGenerationAvailable.value = runtime?.courseGenerationAvailable === true;
  }
}

const bookRevision = ref(0);
let loginDestination: 'mistakes' | 'learning-analysis' | undefined;
provide(quizFollowupContext, {
  course: () => courseId.value,
  identity: () => sessionReady.value ? session.value : undefined,
  login: () => openAccount('登录后使用 AI 讲解'),
  invalid: () => {
    if (page.value === 'mistakes') bookRevision.value++;
    else if (lessonView.value === 'practice') retry.value++;
  },
});

function navigate(name: string) {
  if (!signedIn.value && privatePages.includes(name)) {
    openAccount(name === 'mistakes' ? '登录后查看错题本' : '登录后查看个人学习空间');
    if (name === 'mistakes' || name === 'learning-analysis') loginDestination = name;
    return;
  }
  if (!settings.value && ['connections','preferences'].includes(name)) {
    settingsReturn.value = route.fullPath;
    if (owner.value) writeStored(`edumind:settings:return:${owner.value}`, settingsReturn.value);
  }
  if (name === 'learning-analysis') void router.push('/learning-analysis');
  else void router.push({ name });
}
function suggestGoal(value: string) { goalSuggestion.value = value; navigate('learning'); }
function openAccount(reason = '登录 / 注册', details = false) {
  loginDestination = undefined;
  accountError.value = '';
  accountDetails.value = details;
  accountDialog.value = reason;
}
function requestGeneration(goal: string) {
  transitionDraft.value = goal;
  openAccount('登录后生成课程');
}
function closeAccount() {
  loginDestination = undefined;
  accountDialog.value = '';
  accountError.value = '';
}

function resetSessionCache() {
  try {
    for (let index = sessionStorage.length - 1; index >= 0; index--) {
      const key = sessionStorage.key(index);
      if (key?.startsWith('edumind:')) sessionStorage.removeItem(key);
    }
  } catch { /* Owner-scoped persistence is optional. */ }
}

async function showSession(next: Session | undefined, ticket: number, keepGoal = false, runtimeRead = false) {
  const previous = session.value;
  if (ticket !== inspection || disposed) return;
  if (previous?.owner !== next?.owner || previous?.guest !== next?.guest) {
    sessionReady.value = false;
    await nextTick();
    if (ticket !== inspection || disposed) return;
    if (previous && previous.owner !== next?.owner) {
      resetSessionCache();
      if (!keepGoal) closeAccount();
    }
    pendingEntry = undefined;
    selection.value = undefined;
    selectedCourse.value = '';
    selectedOperation.value = '';
    access.value = undefined;
    settingsReturn.value = '/';
    catalogCourseActive.value = false;
    legacyCourseActive.value = false;
    goalSuggestion.value = '';
    if (!keepGoal) transitionDraft.value = '';
    epoch.value++;
    if (!runtimeRead && mode.value === 'dynamic') {
      courseGenerationAvailable.value = false;
      if (next) {
        const runtime = await loadRuntimeScope().catch(() => undefined);
        if (ticket !== inspection || disposed) return;
        courseGenerationAvailable.value = runtime?.courseGenerationAvailable === true;
      }
    }
  }
  session.value = next;
  if (next && !next.guest) markAccount(true);
  clearTimeout(expiry);
  if (next?.expiresAt) {
    const remaining = Date.parse(next.expiresAt) - Date.now();
    if (Number.isFinite(remaining)) expiry = setTimeout(() => void verifySession(true), Math.min(2_147_483_647, Math.max(200, remaining)));
  }
  const returnPath = readStored<string>(`edumind:settings:return:${owner.value}`);
  if (typeof returnPath === 'string' && returnPath.startsWith('/') && !returnPath.startsWith('//')
    && !['connections', 'preferences', 'not-found'].includes(String(router.resolve(returnPath).name))) {
    settingsReturn.value = returnPath;
  }
  sessionReady.value = Boolean(next);
}

async function load() {
  if (working.value) return;
  const readOnlyEntry = settings.value;
  if (readOnlyEntry) sessionReady.value = false;
  const ticket = ++inspection;
  error.value = '';
  checking.value = true;
  try {
    const runtime = await loadRuntimeScope();
    if (ticket !== inspection || disposed) return;
    courseGenerationAvailable.value = runtime.courseGenerationAvailable;
    mode.value = runtime.mode;
    const current = await (!readOnlyEntry && !settings.value && firstLoad && !hadAccount() ? ensureSession() : readSession());
    if (ticket !== inspection || disposed) return;
    firstLoad = false;
    await showSession(current, ticket, false, true);
  } catch (failure) {
    if (ticket === inspection) {
      if (mode.value && failure instanceof SessionError && failure.status === 401) {
        await showSession(undefined, ticket);
        if (!settings.value) openAccount('会话已结束，请重新登录');
      } else error.value = '无法读取课程入口，请重试。';
    }
  } finally {
    if (ticket === inspection) checking.value = false;
  }
}

async function verifySession(mask = false) {
  if (!mode.value || working.value || logoutPending.value) return;
  if (mask) closeAccount();
  const ticket = ++inspection;
  if (mask) {
    sessionReady.value = false;
    checking.value = true;
  }
  try {
    await showSession(await readSession(AbortSignal.timeout(15000)), ticket);
    if (ticket === inspection) error.value = '';
  } catch (failure) {
    if (ticket !== inspection) return;
    if (failure instanceof SessionError && failure.status === 401) {
      const wasAccount = signedIn.value;
      await showSession(undefined, ticket);
      if (wasAccount) openAccount('会话已结束，请重新登录');
    } else {
      sessionReady.value = false;
      error.value = '会话暂时无法核验，请重试。';
    }
  } finally {
    if (ticket === inspection) checking.value = false;
  }
}

function announceSession() {
  channel?.postMessage('changed');
  try { localStorage.setItem(authEvent, crypto.randomUUID()); } catch { /* Visibility checks still verify the session. */ }
}
function onAuthChanged(event: StorageEvent) {
  if (event.key === authEvent && !channel) void verifySession(true);
}
function onVisibilityChange() {
  if (document.visibilityState === 'visible' && signedIn.value) void verifySession(false);
}
function onPageShow(event: PageTransitionEvent) {
  if (event.persisted) void verifySession(true);
}
function onPageHide(event: PageTransitionEvent) {
  if (event.persisted && signedIn.value) sessionReady.value = false;
}
const stopGuard = router.beforeEach(async (_to, from) => {
  if (from.name && signedIn.value && !working.value) await verifySession();
});

async function authenticate(action: 'login' | 'register', credentials: AccountCredentials) {
  if (working.value || logoutPending.value) return;
  const ticket = ++inspection;
  working.value = true;
  checking.value = false;
  accountError.value = '';
  try {
    const next = await submitAccount(action, credentials);
    await showSession(next, ticket, true);
    if (ticket !== inspection || disposed) return;
    const destination = loginDestination;
    closeAccount();
    if (destination && !next.guest) navigate(destination);
    announceSession();
  } catch (failure) {
    accountError.value = failure instanceof SessionError
      ? ({ INVALID_CREDENTIALS: '用户名、邮箱或密码不正确。', ACCOUNT_CONFLICT: '该标识已被使用，请登录或换一个标识。',
        VALIDATION_ERROR: '请检查用户名、邮箱及密码格式。', RATE_LIMITED: '尝试次数过多，请稍后重试。',
        SESSION_EXISTS: '账号状态已变化，请关闭窗口后重试。' } as Record<string, string>)[failure.code]
        ?? '账号服务暂时无法使用，请重试。'
      : '账号服务暂时无法使用，请重试。';
  } finally { working.value = false; }
}

async function signOut() {
  if (working.value) return;
  const ticket = ++inspection;
  working.value = true;
  logoutPending.value = true;
  sessionReady.value = false;
  checking.value = false;
  error.value = '';
  closeAccount();
  transitionDraft.value = '';
  try {
    const current = await readSession().catch(failure => {
      if (failure instanceof SessionError && failure.status === 401) return undefined;
      throw failure;
    });
    if (session.value && current && session.value.owner !== current.owner) {
      await showSession(current, ticket);
    } else {
      await logoutAccount(current?.csrf);
      markAccount(false);
      await showSession(undefined, ticket);
      await router.replace({ name: 'learning' });
      await showSession(await ensureSession(fetch, true), ticket);
    }
    logoutPending.value = false;
    announceSession();
  } catch {
    error.value = '退出登录未能确认，请重试。';
  } finally { working.value = false; }
}
async function continueAsGuest() {
  if (working.value || logoutPending.value) return;
  const ticket = ++inspection;
  checking.value = true;
  try {
    const next = await ensureSession(fetch, true);
    if (next.guest) markAccount(false);
    firstLoad = false;
    await showSession(next, ticket);
    closeAccount();
    error.value = '';
  } catch { error.value = '无法读取当前会话，请重试。'; }
  finally { if (ticket === inspection) checking.value = false; }
}
let stopReconnect: (() => void) | undefined;
onMounted(() => {
  void load();
  if (typeof BroadcastChannel !== 'undefined') {
    channel = new BroadcastChannel(authEvent);
    channel.onmessage = () => void verifySession(true);
  }
  window.addEventListener('storage', onAuthChanged);
  window.addEventListener('pageshow', onPageShow);
  window.addEventListener('pagehide', onPageHide);
  document.addEventListener('visibilitychange', onVisibilityChange);
  stopReconnect = watchSnapshotReconnect(() => { if (signedIn.value) void verifySession(); });
});
onBeforeUnmount(() => {
  disposed = true;
  clearTimeout(expiry);
  stopReconnect?.();
  stopGuard();
  channel?.close();
  window.removeEventListener('storage', onAuthChanged);
  window.removeEventListener('pageshow', onPageShow);
  window.removeEventListener('pagehide', onPageHide);
  document.removeEventListener('visibilitychange', onVisibilityChange);
});

type Selection = { version: number; scene: string };
type Entry = { id: string; operation?: string; resume?: boolean; autoEnter?: boolean; historical?: Selection };
let pendingEntry: Entry | undefined;
const selectedCourse = ref('');
const selectedOperation = ref('');
const selectedVersion = ref(1);
const resumeCue = ref(false);
const autoEnter = ref(false);
const selection = ref<Selection>();
const access = ref<{ course: Course; jobId?: string } | { demo: DemoLesson } | { sharedClassroom: GeneratedDemoLesson } | { generation: ClassroomProgress }>();
const owned = computed(() => access.value && 'course' in access.value ? access.value.course : undefined);
const legacyJobId = computed(() => access.value && 'course' in access.value ? access.value.jobId : undefined);
const legacyPositions = computed(() => legacyJobId.value
  ? coursePositions(owner.value, courseId.value, legacyJobId.value) : undefined);
const legacyPlayer = ref<{ command: (command: 'edumind:pause') => void }>();
watch(lessonView, view => { if (view !== 'classroom') legacyPlayer.value?.command('edumind:pause'); });
const sharedClassroom = computed(() => access.value && 'sharedClassroom' in access.value ? access.value.sharedClassroom : undefined);
const generatedClassroom = computed(() => owned.value?.om_classroom ?? sharedClassroom.value?.om_classroom);
const linkedLegacy = computed(() => {
  const target = targetCue.value?.locator;
  const material = owned.value?.om_classroom;
  if (!material || target?.kind !== 'classroom') return;
  const scene = material.scenes?.find(item => item.id === target.scene);
  const outline = material.outlines?.find(item => item.id === scene?.outlineId);
  if (!scene || !outline) return;
  return { title: material.title, language_directive: material.language_directive,
    scenes: [scene], outlines: [outline] };
});
const shared = computed(() => access.value && 'demo' in access.value ? access.value.demo : undefined);
const generation = computed(() => access.value && 'generation' in access.value ? access.value.generation : undefined);
const failure = ref<'error' | 'forbidden' | 'upgrade' | ''>('');
const retry = ref(0);

async function openHistoryTarget(target: HistoryTarget, signal: AbortSignal) {
  const learner = owner.value;
  const current = () => !signal.aborted && learner === owner.value && signedIn.value;
  const { courseId: course, courseVersion, locator } = target;
  if (locator.kind === 'classroom' || locator.kind === 'handout') {
    if (await readMaterialVersion(course, locator.kind, signal) !== courseVersion || !current()) return false;
    if (target.shared) {
      if (locator.kind !== 'handout') return false;
      return !(await router.push({ name: 'catalog', query: { release: course,
        course_version: courseVersion, anchor: locator.anchor } }));
    }
    return !(await router.push({
      ...courseLocation(course, locator.kind === 'classroom' ? 'classroom' : 'reading'),
      query: resumeQuery(courseVersion, locator),
    }));
  }
  if (target.shared) return false;
  const review = await reviewTarget(target, signal);
  return Boolean(review && current() && !(await router.push({
    ...courseLocation(course, review.view), query: review.query,
  })));
}

async function openOverviewCourse(intent: CourseIntent) {
  jumpError.value = '';
  if (intent.action === 'analysis') {
    void router.push(courseLocation(intent.courseId, 'analysis'));
    return;
  }
  try {
    const learner = owner.value;
    const signal = AbortSignal.timeout(15000);
    const position = intent.position;
    const version = await readMaterialVersion(intent.courseId, position?.locator.kind ?? 'handout', signal);
    if (learner !== owner.value || !signedIn.value || page.value !== 'learning-analysis') return;
    await router.push({ name: 'catalog', query: {
      release: intent.courseId, course_version: position?.course_version ?? version,
      anchor: position?.locator.kind === 'handout' ? position.locator.anchor : undefined,
    } });
  } catch {
    if (page.value === 'learning-analysis' && signedIn.value) jumpError.value = '目前无法打开这门共享课程。';
  }
}

function enter(id: string, view?: 'outline' | LessonView, intent: Omit<Entry, 'id'> = {}) {
  const entry = { id, ...intent };
  pendingEntry = entry;
  void router.push(courseLocation(id, view)).finally(() => {
    if (pendingEntry === entry) pendingEntry = undefined;
  });
}
function openLibraryCourse(course: PersonalCourse) {
  const position = course.position;
  if (course.actions.includes('open_course') && position && position.course_version === course.course_version) {
    void router.push({
      ...courseLocation(course.course_id, position.locator.kind === 'handout' ? 'reading' : 'classroom'),
      query: resumeQuery(position.course_version, position.locator),
    });
  } else if (course.actions.includes('open_course')) openClassroom(course.course_id, '', true);
  else if (course.actions.includes('view_progress')) enter(course.course_id, 'classroom');
}
function returnToLibrary() {
  const previous = router.options.history.state.back;
  if (typeof previous === 'string' && router.resolve(previous).name === 'learning') router.back();
  else void router.push({ name: 'learning', query: page.value === 'catalog' ? { library: 'shared' } : {} });
}
function openSharedNode(release: string, version: string, anchor: string) {
  void router.push({ name: 'catalog', query: { release, course_version: version, anchor } });
}
function openSharedCourse(course: SharedCourse) {
  openSharedNode(course.release_id, course.course_version, course.node_id);
}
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
function selectView(view: LessonView) {
  const { submission, question } = route.query;
  const returning = view === 'practice' && lessonView.value !== 'practice' && submission && question;
  void router.push({ ...courseLocation(courseId.value, view), query: returning ? { submission, question } : {} });
}
function openMaterial(target: MaterialTarget, submission: string, question: string) {
  const view = target.chapter ? 'reading' : 'classroom';
  void router.push({ ...courseLocation(courseId.value, view), query: { submission, question } });
}

const displayTitle = ref('');
watch([courseId, mode, retry, outlinePage, owner, sessionReady], async ([id, runtime, , , learner, ready], [oldId, oldMode, , , oldOwner], onCleanup) => {
  displayTitle.value = '';
  access.value = undefined;
  failure.value = '';
  if (!id || !runtime || !ready) return;
  if (!learner || !signedIn.value) { failure.value = 'forbidden'; return; }
  const intent = pendingEntry?.id === id ? pendingEntry : undefined;
  pendingEntry = undefined;
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  const { signal } = controller;
  if (id !== oldId || runtime !== oldMode || learner !== oldOwner || intent) {
    resumeCue.value = Boolean(intent?.resume) || route.query.resume === '1';
    autoEnter.value = Boolean(intent?.autoEnter);
    selection.value = intent?.historical;
    selectedCourse.value = id;
    position(1);
    setOperation(intent?.operation || readStored<string>(`edumind:free:operation:${owner.value}:${id}`) || '');
  }
  try {
    const samples = testCourseCatalog.value ? await listDemoCourses(signal) : null;
    if (signal.aborted) return;
    const isSample = samples?.some(item => item.topic === id || item.course_id === id);
    const progress = isSample ? undefined : await readClassroomProgress(id, signal).catch(error => {
      if (error instanceof FreeCourseError && [404, 422].includes(error.status)) return undefined;
      throw error;
    });
    if (signal.aborted) return;
    if (progress && !(progress.job.status === 'succeeded' && (!progress.job.progress?.scenes.length || progress.classroom?.scene))) {
      if (page.value !== 'course') {
        await router.replace(courseLocation(id, 'classroom'));
        if (signal.aborted) return;
      }
      access.value = { generation: progress };
      return;
    }
    const result: { course?: Course; demo?: DemoLesson; sharedClassroom?: GeneratedDemoLesson } =
      isSample ? await readTestCourse(id, signal) : { course: await readCourse(id, signal) };
    if (signal.aborted) return;
    if (result.course) {
      // Library metadata is optional for older courses and never changes the lesson.
      void readLibraryCourse(id, signal).then(card => {
        if (!signal.aborted) displayTitle.value = card.display_title;
      }).catch(() => { /* Keep the original title if metadata is unavailable. */ });
      const { head } = result.course;
      const saved = resumeCue.value ? readStored<Selection>(`edumind:free:reading:${owner.value}:${id}`) : null;
      const remembered = saved && head?.version === saved.version
        ? head.scenes.find(scene => scene.scene_id === saved.scene && scene.scene_version_id)
        : undefined;
      const available = remembered ?? head?.scenes.find(scene => scene.scene_version_id);
      if (!selection.value && head && available) {
        selection.value = { version: head.version, scene: available.scene_id };
      }
      if (selection.value) position(selection.value.version);
      access.value = { course: result.course, jobId: progress?.job.job_id };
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
  if (lessonView.value === 'analysis' && !owned.value?.om_classroom) {
    void router.replace(courseLocation(courseId.value, 'classroom'));
    return;
  }
  if (generatedClassroom.value) {
    if (page.value === 'course' && lessonView.value === 'classroom') {
      if (owned.value) saveBookmark(owner.value, { course: courseId.value });
    } else if (!owned.value || page.value !== 'course' || (lessonView.value === 'reading' && !legacyJobId.value)) {
      void router.replace(courseLocation(courseId.value, 'classroom'));
    }
  } else if (page.value === 'course-entry' || (page.value === 'course' && owned.value && !selection.value)) {
    void router.replace(courseLocation(courseId.value, shared.value || selection.value ? 'classroom' : 'outline'));
  }
});
</script>

<template>
  <WorkspaceShell
    :page="courseId ? 'learning' : page"
    :focus-key="courseId ? courseId + (page === 'outline' ? ':outline' : '') : page"
    :standalone="settings"
    :dynamic="mode === 'dynamic'"
    :compact-lesson="!!localRelease || page === 'course' && (Boolean(generatedClassroom || generation) || ['stack', 'head'].includes(shared?.item.topic ?? ''))"
    :course-active="Boolean(courseId)
      || (page === 'catalog' && (catalogCourseActive || !!localRelease))
      || (page === 'legacy' && legacyCourseActive)"
    :account="sessionReady && signedIn ? session?.identifier : null"
    :account-owner="sessionReady ? owner : undefined"
    :test-course-catalog="testCourseCatalog"
    :preserve-focus="page === 'learning-analysis' && analysisView === 'history'"
    :account-busy="working || logoutPending"
    @navigate="navigate"
    @account="openAccount(undefined, sessionReady && signedIn)"
    @logout="signOut"
  >
    <WorkspaceState
      v-if="!settings && (!mode || !sessionReady)"
      :kind="error ? 'error' : checking || working || !mode ? 'loading' : 'forbidden'"
      :detail="error || (checking || working || !mode ? '正在读取课程入口。' : '请登录或继续以访客学习。')"
      :retry="Boolean(error)"
      :retry-label="logoutPending ? '重试' : undefined"
      @retry="logoutPending ? signOut() : firstLoad ? load() : verifySession(true)"
    />
    <div
      v-if="!settings && mode && !sessionReady && !checking && !working && !logoutPending"
      class="account-actions"
    >
      <button
        class="primary"
        type="button"
        @click="openAccount()"
      >
        登录 / 注册
      </button>
      <button
        class="secondary"
        type="button"
        @click="continueAsGuest"
      >
        以访客继续
      </button>
    </div>
    <WorkspaceState
      v-else-if="!settings && sessionReady && requiresAccount"
      kind="forbidden"
      detail="登录后可查看个人学习空间。"
    />
    <button
      v-if="sessionReady && requiresAccount"
      class="primary account-action"
      type="button"
      @click="openAccount('登录后查看个人学习空间')"
    >
      登录 / 注册
    </button>
    <BasicSettings
      v-if="settings"
      :initial="page === 'preferences' ? 'tasks' : 'providers'"
      :owner="sessionReady && signedIn ? owner : ''"
      :csrf="sessionReady && signedIn ? session?.csrf : undefined"
      :busy="checking || working || logoutPending"
      :error="Boolean(error)"
      @retry="load()"
      @login="openAccount()"
      @close="router.push(settingsReturn)"
      @updated="settingsUpdated"
    />
    <template v-if="mode && sessionReady && !requiresAccount">
      <section v-show="page === 'learning'">
        <LearningHome
          :key="epoch"
          :active="page === 'learning'"
          :allow-private="signedIn"
          :initial-goal="transitionDraft"
          :mode="mode"
          :course-generation-available="courseGenerationAvailable && !dailyPaused"
          :home-view="homeView"
          :suggested-goal="goalSuggestion"
          @request-account="requestGeneration"
          @clear-suggestion="goalSuggestion = ''"
          @request-library-login="openAccount('登录后查看最近学习')"
          @personal="openLibraryCourse"
          @practice="course => router.push(courseLocation(course.course_id, 'practice'))"
          @shared="openSharedCourse"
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
        <button
          v-if="failure === 'forbidden' && !signedIn"
          class="primary account-action"
          type="button"
          @click="openAccount('登录后查看个人课程')"
        >
          登录 / 注册
        </button>
        <WorkspaceState
          v-else-if="!failure && (!access || checkingCue || page === 'course-entry')"
          kind="loading"
          detail="正在读取课程。"
        />
        <ProgressiveClassroom
          v-else-if="!failure && generation && page === 'course'"
          :key="owner + ':' + courseId + ':' + generation.job.job_id"
          :initial="generation"
          :target-cue="targetCue"
          :view="lessonView"
          :owner="owner"
          @view="selectView"
          @material="openMaterial"
          @home="returnToLibrary"
        />
        <main
          v-else-if="!failure && generatedClassroom && page === 'course'"
          :key="owner + ':' + courseId"
          class="generated-course"
        >
          <header class="generated-course-header">
            <button
              class="secondary"
              type="button"
              :aria-label="sharedClassroom ? '返回测试课程目录' : '返回我的学习'"
              @click="sharedClassroom ? navigate('tests') : returnToLibrary()"
            >
              ←
            </button>
            <component
              :is="['practice', 'analysis'].includes(lessonView) ? 'p' : 'h1'"
              class="course-title-label"
              :title="displayTitle || generatedClassroom.title"
            >
              {{ displayTitle || generatedClassroom.title }}
            </component>
            <GeneratedCourseNav
              v-if="owned"
              :view="lessonView"
              :reading-available="Boolean(legacyJobId)"
              analysis-available
              @select="selectView"
            />
            <p v-if="sharedClassroom">
              {{ testCourseReview(sharedClassroom.item.review) }}
            </p>
          </header>
          <div v-show="lessonView === 'classroom'">
            <CourseClassroomPlayer
              v-if="lessonView === 'classroom' || legacyPlayer"
              ref="legacyPlayer"
              :artifact="linkedLegacy ?? generatedClassroom"
              :learning-scope="owned ? { owner, course: courseId } : undefined"
              :learning-visible="lessonView === 'classroom'"
            />
          </div>
          <CourseHandout
            v-if="owned && lessonView === 'reading' && legacyJobId"
            :course="courseId"
            :owner="owner"
            :title="generatedClassroom.title"
            :artifact="generatedClassroom"
            :positions="legacyPositions"
            :target-cue="targetCue"
            status="succeeded"
          />
          <CourseAnalysis
            v-if="owned && lessonView === 'analysis'"
            :course="courseId"
            :owner="owner"
          />
          <GeneratedCoursePractice
            v-if="owned && lessonView === 'practice'"
            :key="owner + ':' + courseId"
            :course="courseId"
            :owner="owner"
            :classroom="generatedClassroom"
            :reading-available="Boolean(legacyJobId)"
            @material="openMaterial"
          />
        </main>
        <CourseOutline
          v-else-if="!failure && page === 'outline' && owned && !generatedClassroom"
          :key="courseId"
          :course-id="courseId"
          :operation-id="selectedOperation"
          :display-title="displayTitle"
          :auto-enter="autoEnter"
          :mode="mode"
          @learn="learn"
          @back="returnToLibrary"
        />
        <CourseWorkspace
          v-else-if="!failure && page === 'course' && owned && selection"
          :key="courseId"
          :mode="mode"
          :course-id="courseId"
          :resume-cue="resumeCue"
          :display-title="displayTitle"
          :restore-reading="resumeCue"
          :initial-version="selection.version"
          :initial-scene="selection.scene"
          :operation-id="selectedOperation"
          :view="lessonView"
          @view="selectView"
          @outline="manageCourse(courseId, selectedOperation)"
          @home="returnToLibrary"
          @position="position"
          @operation="setOperation"
        />
        <DemoCourse
          v-else-if="!failure && shared"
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
      <MistakeBook
        v-if="page === 'mistakes'"
        :key="owner + ':' + bookRevision"
        :owner="owner"
        mixed
      >
        <template #variant="{ entry, refresh }">
          <QuizFollowupVariant
            :source="mistakeVariantSource(entry)"
            @mistake="refresh"
          />
        </template>
      </MistakeBook>
      <p
        v-if="cueUnavailable || (!generation && targetCue?.locator.kind === 'classroom' && generatedClassroom && !linkedLegacy)"
        role="status"
        class="account-action"
      >
        原位置不可用，已打开课程。
      </p>
      <p
        v-if="jumpError"
        role="status"
        class="account-action"
      >
        {{ jumpError }}
      </p>
      <LearningAnalysis
        v-if="signedIn && opened.has('learning-analysis')"
        :key="owner"
        :owner="owner"
        :view="analysisView"
        profile-available
        :active="page === 'learning-analysis'"
        :open-history-target="openHistoryTarget"
        @navigate="view => router.push({ name: 'learning-analysis', params: { view } })"
        @course="openOverviewCourse"
      />
      <LearningHistory
        v-if="page === 'history'"
        @restore="restoreAt"
        @manage="manageCourse"
        @classroom="openClassroom"
      />
      <GraphPaths
        v-if="page === 'graph'"
        :course-id="selectedCourse"
        :course-version="selectedVersion"
        @goal="suggestGoal"
        @catalog="navigate('catalog')"
      />
      <TestCourseCatalog
        v-if="testCourseCatalog && page === 'tests'"
        @back="navigate('learning')"
        @classroom="id => openClassroom(id, '', true)"
      />
      <WorkspaceState
        v-else-if="page === 'tests'"
        kind="forbidden"
        detail="当前账号无法访问测试课程。"
      />
      <section v-show="page === 'catalog'">
        <LocalEdition
          v-if="localRelease"
          :key="owner + localRelease"
          :release="localRelease"
          :owner="owner"
          @back="returnToLibrary"
        />
        <CatalogPage
          v-else-if="opened.has('catalog')"
          :guest="!signedIn"
          :resume-target="page === 'catalog' ? sharedCue : undefined"
          @back="returnToLibrary"
          @node="openSharedNode"
          @login="openAccount"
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
    <AccountDialog
      v-if="accountDialog && (!accountDetails || sessionReady)"
      :reason="accountDialog"
      :account="accountDetails ? session?.identifier : null"
      :expires-at="session?.expiresAt"
      :remember="session?.remember"
      :busy="working"
      :error="accountError"
      @close="closeAccount"
      @submit="authenticate"
    />
  </WorkspaceShell>
</template>

<style scoped>
.account-actions { display:flex; gap:10px; margin:16px 24px; }
.account-action { margin:16px 24px; }
.generated-course-header {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 60px;
  flex-wrap: wrap;
  padding: 0 12px;
}

.generated-course-header .course-title-label {
  margin: 0;
  flex:1 1 10rem;
  min-width:0;
  font-size: 1.125rem;
  font-weight: 600;
  line-height: 1.4;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
}
</style>
