<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { CatalogRequestError, ensureCatalogSession, readCatalogIdentity } from '../api/catalog';
import { listCourses, readCourse, readScene, FreeCourseError, readStored, writeStored, type CourseSummary } from '../api/freeCourses';
import { listUnfinishedGenerationJobs, readCourseGenerationJob, submitCourseGenerationJob, type CourseGenerationJob } from '../api/courseGenerationJobs';
import { continuationHint, generationFailure } from '../lessons/generationStatus';
import { fixedClassroomJob, followSnapshot, watchSnapshotReconnect } from '../lessons/courseSnapshots';
import { bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom, planFor } from '../lessons/registry';
import { illustrationFor, illustrationOrder, normalizeCourseSearch } from '../lessons/courseCards';
import CourseCardIllustration from './CourseCardIllustration.vue';
import WorkspaceState from './WorkspaceState.vue';
const props = withDefaults(defineProps<{ mode: 'catalog_only' | 'dynamic'; active?: boolean; suggestedGoal?:string; courseGenerationAvailable?: boolean; proceduralSkillAvailable?: boolean; testCourseCatalog?: boolean }>(), {active:true,suggestedGoal:'',courseGenerationAvailable:false});
const emit = defineEmits<{ open: [course: string, operation: string]; classroom: [course: string, operation: string,resume?:boolean]; manage:[course:string,operation:string]; catalog: []; history: []; clearSuggestion:[]; generationJob: [courseId: string] }>();
const taskEngineMode = ref(false);
const goal = ref(''); const owner = ref('');
const loading = ref(true); const busy = ref(false); const error = ref(''); const listError = ref('');
const courses = ref<CourseSummary[]>([]); const cursor = ref<string | null>(null);
const generationEnabled = computed(() => props.mode === 'dynamic' && props.courseGenerationAvailable);
const canGenerate = generationEnabled;
const unfinished = ref<CourseGenerationJob[]>([]);
const jobsError = ref(false);
const jobLabels = { queued: '排队中', running: '生成中', failed: '生成失败', succeeded: '已完成' };
const pendingOm = new Map<string, string>();
const recent = ref<{course:string;name:string;cue:number;canOpenLesson:boolean}>();
const recentPlan = computed(() => recent.value && planFor(recent.value.course));
const recentRound = computed(() => {
  const plan = recentPlan.value;
  const cue = plan?.cues[recent.value?.cue ?? -1];
  return cue && plan?.rounds[cue.round]?.title;
});
const recentError = ref('');
async function loadRecent(token:number) {
  const id = owner.value;
  const saved = readBookmark(id);
  if (!saved || saved.demo) return;
  let accessibleName: string | undefined;
  try {
    const course = await readCourse(saved.course, controller.signal);
    if (token !== epoch) return;
    accessibleName = course.om_classroom?.title ?? course.original_goal;
    const plan = planFor(saved.course);
    const index = bookmarkIndex(saved, saved.course);
    let cue = -1;
    let canOpenLesson = false;
    if (plan && course.head?.version === plan.version &&
        course.head.scenes.some(item => item.scene_id === plan.scene && item.scene_version_id === plan.sceneVersion)) {
      const projection = await readScene(saved.course, plan.version, plan.scene, controller.signal);
      canOpenLesson = Boolean(bindClassroom(projection));
      if (canOpenLesson) cue = index;
    }
    if (token === epoch) recent.value = { course: saved.course, name: accessibleName, cue, canOpenLesson };
  } catch (failure) {
    if (token !== epoch) return;
    if (accessibleName && failure instanceof FreeCourseError && [404,409].includes(failure.status)) {
      recent.value = {course:saved.course,name:accessibleName,cue:-1,canOpenLesson:false};
    } else if (failure instanceof FreeCourseError && failure.status === 404) {
      try {
        const job = await readCourseGenerationJob(saved.course, controller.signal);
        if (token === epoch) recent.value = { course: saved.course, name: job.goal, cue: -1, canOpenLesson: false };
      } catch (error) {
        if (token !== epoch) return;
        if (error instanceof FreeCourseError && [401, 403, 404].includes(error.status)) saveBookmark(id, null);
        else recentError.value = '上次学习的位置暂时无法读取，请重新读取。';
      }
    } else if (failure instanceof FreeCourseError && [401,403].includes(failure.status)) saveBookmark(id,null);
    else recentError.value = '上次学习的位置暂时无法读取，请重新读取。';
  }
}
function resumeRecent() {
  const entry = recent.value;
  if (!entry) return;
  const op = readStored<string>(`edumind:free:operation:${owner.value}:${entry.course}`) ?? '';
  if (entry.canOpenLesson) emit('classroom',entry.course,op,entry.cue >= 0);
  else emit('classroom', entry.course, op, true);
}
let epoch = 0;
let controller = new AbortController();
let refreshTimer: ReturnType<typeof setTimeout> | undefined;
let stopReconnect: (() => void) | undefined;
function scheduleJobsRefresh() {
  clearTimeout(refreshTimer);
  if (props.active && (jobsError.value || unfinished.value.some(job =>
    job.status === 'running' || job.status === 'queued' || job.resume_blocker === 'RETRY_AFTER'))) {
    refreshTimer = setTimeout(() => void observeHome(), 3000);
  }
}
async function observeHome(reloadCatalog = false) {
  if (!props.active) return;
  clearTimeout(refreshTimer);
  if (busy.value || loading.value) {
    refreshTimer = setTimeout(() => void observeHome(reloadCatalog), 1000);
    return;
  }
  const token = epoch;
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  loading.value = true;
  try {
    const identity = await readCatalogIdentity(signal);
    if (token !== epoch) return;
    if (identity.owner !== owner.value) {
      await initialize();
      return;
    }
    if (!props.courseGenerationAvailable && !props.testCourseCatalog) return;
    const incoming = await listUnfinishedGenerationJobs(signal);
    const previous = new Map(unfinished.value.map(job => [job.job_id, job]));
    const merged = await Promise.all(incoming.map(async latest => {
      const current = previous.get(latest.job_id);
      let initial = true;
      return await followSnapshot(current, () => {
        if (!initial) return readCourseGenerationJob(latest.course_id, signal);
        initial = false;
        return Promise.resolve(latest);
      }, value => value, fixedClassroomJob) ?? current ?? latest;
    }));
    if (token !== epoch) return;
    if (reloadCatalog || merged.some(job => job.status === 'succeeded')
      || unfinished.value.some(job => !merged.some(value => value.job_id === job.job_id))) {
      // A published job leaves the unfinished page. Read its course card before dropping the job.
      const drafts = await listCourses('', signal);
      if (token !== epoch) return;
      courses.value = drafts.items;
      cursor.value = drafts.next_cursor;
    }
    unfinished.value = merged.filter(job => job.status !== 'succeeded');
    jobsError.value = false;
  } catch (failure) {
    if (token !== epoch) return;
    if (failure instanceof CatalogRequestError && [401, 403].includes(failure.status)) {
      courses.value = [];
      unfinished.value = [];
      recent.value = undefined;
      owner.value = '';
    }
    jobsError.value = true;
  } finally {
    if (token === epoch) {
      loading.value = false;
      scheduleJobsRefresh();
    }
  }
}
watch(goal, () => { if (owner.value) writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value }); });
async function initialize(): Promise<void> {
  clearTimeout(refreshTimer);
  controller.abort();
  controller = new AbortController();
  const token = ++epoch; loading.value = true; listError.value = ''; jobsError.value = false; recent.value = undefined; recentError.value = '';
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (owner.value !== session.owner) { unfinished.value = []; courses.value = []; cursor.value = null; goal.value = ''; owner.value = session.owner; const saved = readStored<{goal: string; language: string}>(`edumind:free:goal:${owner.value}`); if (saved && typeof saved.goal === 'string') { goal.value = saved.goal; } }
    const signal = controller.signal;
    const jobsRead = Promise.allSettled([
      props.courseGenerationAvailable || props.testCourseCatalog
        ? listUnfinishedGenerationJobs(signal) : [],
    ] as const);
    // Read courses after unfinished jobs so a concurrent publication appears in at least one.
    const [[jobs], [drafts]] = await Promise.all([
      jobsRead,
      jobsRead.then(() => Promise.allSettled([listCourses('', signal), loadRecent(token)] as const)),
    ]);
    if (token !== epoch) return;
    if (jobs.status === 'fulfilled') {
      const published = new Set(drafts.status === 'fulfilled'
        ? drafts.value.items.filter(course => course.om_classroom_title).map(course => course.course_id)
        : []);
      unfinished.value = jobs.value.filter(job => !published.has(job.course_id));
    }
    else jobsError.value = true;
    if (drafts.status === 'fulfilled') {
      courses.value = drafts.value.items;
      cursor.value = drafts.value.next_cursor;
    } else {
      listError.value = '暂时无法读取个人课程，请重新读取。';
    }
  } catch { if (token === epoch) listError.value = '无法读取当前学习身份，请重试。'; }
  finally { if (token === epoch) { loading.value = false; scheduleJobsRefresh(); } }
}
async function more(): Promise<void> {
  if (loading.value || !cursor.value) return; const token = epoch; loading.value = true;
  try { const result = await listCourses(cursor.value, controller.signal); if (token !== epoch) return; courses.value = [...courses.value, ...result.items.filter(c => !courses.value.some(old => old.course_id === c.course_id))]; cursor.value = result.next_cursor; }
  catch { if (token === epoch) listError.value = '更多记录未能读取，可重试。'; }
  finally { if (token === epoch) loading.value = false; }
}
async function start(): Promise<void> {
  const target = goal.value.trim();
  if (busy.value || !target || target.length > 4000) return;
  if (!generationEnabled.value) {
    const saved = writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value });
    error.value = saved ? '目标已保存在此标签页。' : '未能保存，刷新前请复制目标。';
    return;
  }
  busy.value = true; error.value = ''; const token = epoch;
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (session.owner !== owner.value) { error.value = '学习身份已变化，请重新读取后提交。'; courses.value = []; return; }
    const skill = taskEngineMode.value;
    const slot = `edumind:om:${skill ? "skill-submit" : "submit"}:${session.owner}:${target}`;
    const saved = pendingOm.get(slot) ?? readStored<string>(slot);
    const requestKey = typeof saved === 'string' && saved ? saved : crypto.randomUUID();
    pendingOm.set(slot, requestKey);
    writeStored(slot, requestKey);
    const job = skill ? await submitCourseGenerationJob(target, session.csrf, requestKey, true)
      : await submitCourseGenerationJob(target, session.csrf, requestKey);
    pendingOm.delete(slot);
    try { sessionStorage.removeItem(slot); } catch { /* The acknowledged request is already durable. */ }
    if (token === epoch && props.active) emit('generationJob', job.course_id);
  } catch (failure) {
    if (token === epoch) {
      error.value = failure instanceof FreeCourseError && failure.code === 'OM_GENERATION_DISABLED'
        ? '当前未开放课程生成，目标已保留。'
        : failure instanceof FreeCourseError && failure.code === 'SKILL_DISABLED'
          ? '当前服务未开放操作练习，目标已保留。'
          : '暂时无法确认提交。可以保留目标，重试同一请求。';
    }
  }
  finally { if (token === epoch) busy.value = false; }
}
const keyword = ref('');
const appliedKeyword = ref('');
watch(keyword, value => { if (!value.trim()) appliedKeyword.value = ''; });
const cards = computed(() => {
  return courses.value
    .filter(course => !props.testCourseCatalog || course.om_classroom_title)
    .map(course => {
      const illustration = illustrationFor(course.course_id, course.head_version);
      return {
        id: course.course_id, course,
        title: illustration?.title ?? course.om_classroom_title ?? course.original_goal,
        goal: course.original_goal, version: illustration?.plan.version ?? course.head_version, illustration,
      };
    })
    .sort((a, b) => illustrationOrder(a.illustration) - illustrationOrder(b.illustration));
});
const matches = computed(() => cards.value.filter(({goal, illustration, title}) => {
  const term = appliedKeyword.value;
  return normalizeCourseSearch(title).includes(term) || normalizeCourseSearch(goal).includes(term) ||
    illustration?.keywords.some(alias => term.includes(alias));
}));
const visibleCards = computed(() => matches.value.length ? matches.value : cards.value);
function openCard(card: typeof cards.value[number]): void {
  const course = card.course;
  const operation = readStored<string>(`edumind:free:operation:${owner.value}:${course.course_id}`) ?? '';
  if (card.illustration || course.om_classroom_title) emit('classroom', course.course_id, operation);
  else emit('open', course.course_id, operation);
}
watch(() => props.active, value => {
  if (value) void initialize();
  else { epoch += 1; controller.abort(); clearTimeout(refreshTimer); loading.value = false; busy.value = false; }
});
onMounted(() => {
  stopReconnect = watchSnapshotReconnect(() => { void observeHome(true); });
  if (props.active) void initialize();
});
onBeforeUnmount(() => {
  epoch += 1;
  controller.abort();
  clearTimeout(refreshTimer);
  stopReconnect?.();
});
</script>
<template>
  <main class="learning-home">
    <section
      class="surface goal-card"
      aria-labelledby="goal-title"
    >
      <h1 id="goal-title">
        今天，你想弄懂什么？
      </h1>
      <div
        v-if="suggestedGoal"
        class="goal-suggestion"
        aria-label="待确认节点目标"
        role="region"
      >
        <h2>从图谱带来的目标</h2>
        <p>{{ suggestedGoal }}</p>
        <p>确认后将替换当前目标。</p>
        <div class="action-row">
          <button
            class="secondary"
            type="button"
            @click="goal = suggestedGoal; emit('clearSuggestion')"
          >
            确认替换目标输入
          </button>
          <button
            class="secondary"
            type="button"
            @click="emit('clearSuggestion')"
          >
            保留原输入
          </button>
        </div>
      </div>
      <form @submit.prevent="start">
        <label for="learning-goal">这次学习的目标</label>
        <textarea
          id="learning-goal"
          v-model="goal"
          rows="3"
          maxlength="4000"
          :readonly="busy"
          placeholder="例如：我懂 C 的基础语法，想看明白链表头插法的指针变化"
        />
        <label
          v-if="generationEnabled"
          class="skill-mode"
        >
          <input
            v-model="taskEngineMode"
            type="checkbox"
            :disabled="busy || !proceduralSkillAvailable"
          >
          操作练习
          <small v-if="!proceduralSkillAvailable">当前服务未开放</small>
        </label>
        <div class="goal-footer">
          <button
            class="primary"
            type="submit"
            :disabled="busy || loading || !goal.trim()"
          >
            {{ busy ? '正在确认请求…' : generationEnabled ? '生成我的课程' : '保存学习目标' }}
          </button>
        </div>
        <p
          v-if="!canGenerate"
          class="goal-mode"
        >
          课程生成暂停，可继续学习已有课程。
        </p>
        <p
          v-if="error"
          class="home-error"
          :role="generationEnabled ? 'alert' : 'status'"
        >
          {{ error }}
        </p>
      </form>
    </section>

    <section aria-labelledby="recent-title">
      <div class="home-section-heading">
        <h2 id="recent-title">
          继续学习
        </h2>
        <button
          class="text-action"
          type="button"
          @click="emit('history')"
        >
          查看学习记录
        </button>
      </div>
      <div
        v-if="recent"
        class="surface recent-course"
      >
        <div class="recent-description">
          <h3>{{ recent.cue >= 0 ? recentPlan?.title : '上次打开 · '+recent.name }}</h3>
          <p>{{ recent.cue >= 0 ? recentRound : '仅有课程记录，将重新打开课程。' }}</p>
        </div>
        <button
          class="primary"
          type="button"
          @click="resumeRecent"
        >
          {{ recent.cue >= 0 ? '继续学习' : '再次打开' }}
        </button>
      </div>
      <p
        v-else-if="recentError"
        class="surface recent-empty"
        role="status"
      >
        {{ recentError }}
      </p>
      <p
        v-else
        class="surface recent-empty"
      >
        {{ loading ? '正在读取上次学习的位置…' : '打开课程后，可以从这里继续。' }}
      </p>
    </section>

    <section
      v-if="unfinished.length || jobsError"
      aria-labelledby="generation-records-title"
    >
      <div class="home-section-heading">
        <h2 id="generation-records-title">
          课程生成记录
        </h2>
        <button
          class="text-action"
          type="button"
          :disabled="loading || busy"
          @click="initialize"
        >
          刷新生成记录
        </button>
      </div>
      <p
        v-if="jobsError"
        class="surface recent-empty"
        role="status"
      >
        暂时无法读取生成记录。
      </p>
      <ul class="generation-records">
        <li
          v-for="job in unfinished"
          :key="job.job_id"
          class="surface recent-course"
        >
          <div class="recent-description">
            <h3>{{ job.goal }}</h3>
            <p>
              {{ jobLabels[job.status] }}<template v-if="job.progress?.scenes.length">
                · 已保存 {{ job.progress.completed }} / {{ job.progress.scenes.length }} 幕
              </template>
            </p>
            <p v-if="job.status === 'failed'">
              <template v-if="job.progress?.scene_order">
                第 {{ job.progress.scene_order }} 幕 ·
              </template>{{ generationFailure(job) }}{{ continuationHint(job, job.progress?.completed ?? 0) }}
            </p>
          </div>
          <button
            class="secondary"
            type="button"
            @click="emit('generationJob', job.course_id)"
          >
            进入课堂
          </button>
        </li>
      </ul>
    </section>

    <section aria-labelledby="course-list-title">
      <div class="home-section-heading">
        <h2 id="course-list-title">
          课程
        </h2>
        <button
          class="text-action"
          type="button"
          @click="emit('catalog')"
        >
          {{ testCourseCatalog ? '打开测试课程目录' : '打开签核课程目录' }}
        </button>
      </div>
      <form
        v-if="cards.length"
        class="course-search"
        role="search"
        aria-label="查找已加载的课程"
        @submit.prevent="appliedKeyword = normalizeCourseSearch(keyword)"
      >
        <label
          class="visually-hidden"
          for="course-keyword"
        >课程关键词</label>
        <input
          id="course-keyword"
          v-model="keyword"
          type="search"
          placeholder="例如：出栈、查找"
          autocomplete="off"
        >
        <button
          class="secondary"
          type="submit"
        >
          找课程
        </button>
      </form>
      <p
        v-if="appliedKeyword && cards.length"
        class="search-feedback"
        role="status"
      >
        {{ matches.length ? `找到 ${matches.length} 门相关课程。` : '暂时没有匹配的课程，下面是已加载的课程。' }}
      </p>
      <WorkspaceState
        v-if="loading && !cards.length"
        kind="loading"
        detail="正在读取课程。"
      />
      <WorkspaceState
        v-if="listError"
        kind="error"
        :detail="listError"
        retry
        @retry="initialize"
      />
      <WorkspaceState
        v-else-if="!loading && !cards.length"
        kind="empty"
        :detail="unfinished.length ? '生成完成后，课程会出现在这里。' : testCourseCatalog ? '还没有个人课程。' : '还没有自由课程。你的第一门课程会从这里继续。'"
      />
      <div
        v-if="visibleCards.length"
        class="course-cards"
      >
        <article
          v-for="card in visibleCards"
          :key="card.id"
          :data-course-key="card.id"
          class="surface course-card"
        >
          <CourseCardIllustration
            v-if="card.illustration"
            :kind="card.illustration.kind"
          />
          <div class="course-details">
            <small class="course-state">AI 生成草稿 · 未签核 · {{ card.course.om_classroom_title ? '可播放' : card.version === null ? '尚无可学场景' : `v${card.version}` }}</small>
            <h3>{{ card.title }}</h3>
            <p v-if="card.illustration">
              {{ card.illustration?.plan.goal ?? card.goal }}
            </p>
            <button
              :class="card.illustration || card.course.om_classroom_title ? 'primary' : 'secondary'"
              type="button"
              @click="openCard(card)"
            >
              {{ card.illustration || card.course.om_classroom_title ? '进入课堂' : '继续学习 →' }}
            </button>
          </div>
        </article>
      </div>
      <button
        v-if="cursor"
        class="secondary more-courses"
        type="button"
        :disabled="loading"
        @click="more"
      >
        读取更多课程
      </button>
    </section>
  </main>
</template>

<style scoped>
.learning-home { max-width:1510px; margin:auto; padding:clamp(20px,2.6vw,35px) clamp(18px,3vw,42px) 36px; }
.learning-home > section + section { margin-top:20px; }
.learning-home h2,.learning-home h3,.learning-home p { margin:0; }
.learning-home h1 { margin:0 0 15px; font-family:inherit; font-size:clamp(26px,3vw,38px); font-weight:760; line-height:1.2; letter-spacing:-.045em; }
.goal-card { padding:clamp(17px,2.6vw,26px); }
.goal-card label { display:block; font-size:14px; font-weight:650; }
.goal-card textarea,.goal-card select,.course-search input { border:1px solid #acb7cf; border-radius:8px; background:var(--surface); color:var(--ink); }
.goal-card textarea { display:block; width:100%; min-height:84px; margin-top:6px; padding:10px 12px; resize:vertical; }
.goal-footer,.home-section-heading,.recent-course,.recent-description { display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px 14px; }
.goal-footer { align-items:flex-start; margin-top:12px; }
.goal-footer .primary { margin-inline-start:auto; }
.goal-preferences { padding-top:7px; font-size:14px; }
.goal-preferences summary { cursor:pointer; }
.goal-preferences label { margin-top:8px; }
.goal-preferences select { margin-top:4px; padding:6px; }
.learning-home .goal-mode,.learning-home .home-error { margin-top:10px; font-size:13px; }
.goal-mode { color:var(--muted); }
.home-error { color:#a12830; }
.goal-suggestion { margin-bottom:14px; padding:12px; background:var(--accent-soft); border-radius:8px; }

.home-section-heading { align-items:baseline; margin-bottom:10px; }
.text-action { padding:0; color:var(--accent); border:0; background:none; }
.text-action:hover { text-decoration:underline; }
.recent-course { align-items:center; padding:11px 16px; }
.recent-description { justify-content:flex-start; align-items:baseline; }
.recent-description h3 { font-size:15px; }
.recent-description p,.recent-empty,.search-feedback { color:var(--muted); font-size:14px; }
.recent-empty { padding:12px 16px; }
.generation-records { display:grid; gap:8px; margin:0; padding:0; list-style:none; }
.generation-records h3 { overflow-wrap:anywhere; }

.course-search { display:flex; gap:7px; max-width:375px; }
.course-search input { flex:1; width:0; min-width:0; padding:7px 10px; }
.course-search button { flex:none; }
.learning-home .search-feedback { margin-top:7px; }
.course-cards { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; margin-top:10px; }
.course-card { display:flex; flex-direction:column; padding:10px; }
.course-details { flex:1; display:grid; grid-template-columns:minmax(0,1fr) auto; align-content:center; align-items:center; gap:3px 10px; padding:10px 5px 4px; }
.course-state,.course-details h3,.course-details p { grid-column:1; }
.course-state { color:var(--warning); font-size:12px; }
.course-details h3 { font-size:20px; font-weight:720; }
.course-details p { color:var(--muted); font-size:14px; line-height:1.5; }
.course-details button { grid-column:2; grid-row:1 / span 3; white-space:nowrap; }
.more-courses { margin-top:12px; }
.learning-home .workspace-state { margin:10px 0 0; }
.visually-hidden { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip-path:inset(50%); white-space:nowrap; border:0; }

@media (max-width:720px) {
  .course-cards { grid-template-columns:minmax(0,1fr); }
}
@media (max-width:480px) {
  .course-details button { padding-inline:9px; }
}
.skill-mode { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
</style>
