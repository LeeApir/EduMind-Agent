<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { listDemoCourses, readAccessibleCourse, type DemoCourse } from '../api/demoCourses';
import { ensureCatalogSession } from '../api/catalog';
import { createCourse, listCourses, readScene, FreeCourseError, readStored, writeStored, type CourseSummary, type CreatedCourse, type CreateCourse } from '../api/freeCourses';
import { submitOmCourseJob } from '../api/omCourseJobs';
import { bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom, planFor } from '../lessons/registry';
import { stackPlan } from '../lessons/t127';
import { binaryPlan, binaryValues } from '../lessons/t131';
import StackPlates from './StackPlates.vue';
import WorkspaceState from './WorkspaceState.vue';
const props = withDefaults(defineProps<{ mode: 'catalog_only' | 'dynamic'; active?: boolean; suggestedGoal?:string; generationAvailable?:boolean; omGenerationAvailable?: boolean }>(), {active:true,suggestedGoal:'',generationAvailable:true,omGenerationAvailable:false});
const emit = defineEmits<{ open: [course: string, operation: string]; classroom: [course: string, operation: string,resume?:boolean]; manage:[course:string,operation:string]; catalog: []; history: []; demo: [courseId: string, resume?: boolean]; clearSuggestion:[]; omJob: [courseId: string] }>();
const goal = ref(''); const language = ref<'c' | ''>('c'); const owner = ref('');
const loading = ref(true); const busy = ref(false); const error = ref(''); const listError = ref('');
const courses = ref<CourseSummary[]>([]); const cursor = ref<string | null>(null);
const demos = ref<DemoCourse[] | null>(null);
const demoError = ref(false);
const omEnabled = computed(() => props.mode === 'dynamic' && props.omGenerationAvailable);
const canGenerate = computed(() => props.mode === 'dynamic' && (omEnabled.value || props.generationAvailable));
const pendingOm = new Map<string, string>();
const recent = ref<{course:string;name:string;cue:number;canOpenLesson:boolean;demo?:string}>();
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
  if (!saved) return;
  let accessibleName: string | undefined;
  try {
    const result = await readAccessibleCourse(saved.course, controller.signal);
    if (token !== epoch) return;
    if (result.demo) {
      const lesson = result.demo;
      const cue = lesson.scenes.length === 1 && bindClassroom(lesson.scenes[0]!.scene) ? bookmarkIndex(saved, saved.course) : -1;
      recent.value = { course: saved.course, name: lesson.item.title, cue, canOpenLesson: false, demo: lesson.item.topic };
      return;
    }
    const course = result.course;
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
    } else if (failure instanceof FreeCourseError && [401,403,404].includes(failure.status)) saveBookmark(id,null);
    else recentError.value = '上次学习的位置暂时无法读取，请重新读取。';
  }
}
function resumeRecent() {
  const entry = recent.value;
  if (!entry) return;
  if (entry.demo) { emit('demo', entry.course, entry.cue >= 0); return; }
  const op = readStored<string>(`edumind:free:operation:${owner.value}:${entry.course}`) ?? '';
  if (entry.canOpenLesson) emit('classroom',entry.course,op,entry.cue >= 0);
  else emit('classroom', entry.course, op, true);
}
let epoch = 0; const controller = new AbortController();
type Pending = { signature: string; key: string; body: CreateCourse; receipt?: CreatedCourse };
watch([goal, language], () => { if (owner.value) writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value, language: language.value }); });
async function initialize(): Promise<void> {
  const token = ++epoch; loading.value = true; listError.value = ''; demoError.value = false; recent.value = undefined; recentError.value = '';
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (owner.value !== session.owner) { courses.value = []; cursor.value = null; goal.value = ''; owner.value = session.owner; const saved = readStored<{goal: string; language: string}>(`edumind:free:goal:${owner.value}`); if (saved && typeof saved.goal === 'string') { goal.value = saved.goal; language.value = saved.language === '' ? '' : 'c'; } }
    const [drafts, , publicCourses] = await Promise.allSettled([
      listCourses('', controller.signal), loadRecent(token), listDemoCourses(controller.signal),
    ]);
    if (token !== epoch) return;
    if (publicCourses.status === 'fulfilled') demos.value = publicCourses.value;
    else demoError.value = true;
    if (drafts.status === 'fulfilled') {
      courses.value = drafts.value.items;
      cursor.value = drafts.value.next_cursor;
    } else if (demos.value === null || omEnabled.value) {
      listError.value = '暂时无法读取个人课程，请重新读取。';
    }
  } catch { if (token === epoch) listError.value = '无法读取当前学习身份，请重试。'; }
  finally { if (token === epoch) loading.value = false; }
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
  if (!props.generationAvailable && !omEnabled.value) {
    writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value, language: language.value });
    error.value = '目标已保存在此标签页。';
    return;
  }
  if (props.mode !== 'dynamic') { error.value = '当前只开放签核课程，目标已保留。'; return; }
  busy.value = true; error.value = ''; const token = epoch;
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (session.owner !== owner.value) { error.value = '学习身份已变化，请重新读取后提交。'; courses.value = []; return; }
    if (omEnabled.value) {
      const slot = `edumind:om:submit:${session.owner}:${target}`;
      const saved = pendingOm.get(slot) ?? readStored<string>(slot);
      const requestKey = typeof saved === 'string' && saved ? saved : crypto.randomUUID();
      pendingOm.set(slot, requestKey);
      writeStored(slot, requestKey);
      const job = await submitOmCourseJob(target, session.csrf, requestKey);
      pendingOm.delete(slot);
      try { sessionStorage.removeItem(slot); } catch { /* The acknowledged request is already durable. */ }
      if (token === epoch && props.active) emit('omJob', job.course_id);
      return;
    }
    const body: CreateCourse = { goal: goal.value.trim(), teaching_language: 'zh-CN', code_language: language.value === 'c' ? 'c' : null };
    const signature = JSON.stringify(body); const key = `edumind:free:create:${owner.value}`;
    let pending = readStored<Pending>(key);
    if (!pending || pending.signature !== signature || typeof pending.key !== 'string') pending = { signature, body, key: crypto.randomUUID() };
    writeStored(key, pending);
    const receipt = pending.receipt ?? await createCourse(pending.body, session.csrf, pending.key);
    if (token !== epoch) return;
    pending.receipt = receipt; writeStored(key, pending); writeStored(`edumind:free:operation:${owner.value}:${receipt.course_id}`, receipt.operation_id);
    emit('open', receipt.course_id, receipt.operation_id);
  } catch (failure) {
    if (token === epoch) {
      if (omEnabled.value) {
        error.value = failure instanceof FreeCourseError && failure.code === 'OM_GENERATION_DISABLED'
          ? '当前未开放课程生成，目标已保留。'
          : '暂时无法确认提交。可以保留目标，重试同一请求。';
      } else {
        error.value = failure instanceof Error ? failure.message : '请求未能确认，输入已保留。';
      }
    }
  }
  finally { if (token === epoch) busy.value = false; }
}
const illustratedCourses = [
  { plan: stackPlan, kind: 'stack', title: '栈与后进先出', keywords: ['栈', '盘子', '后进先出', '先进后出', 'stack', 'push', 'pop', 'lifo'] },
  { plan: binaryPlan, kind: 'binary', title: '二分查找', keywords: ['查找', '二分', '折半', '搜索', '有序数组', '升序数组', 'binary search'] },
] as const;
const plateCue = stackPlan.cues[1]!;
const keyword = ref('');
const appliedKeyword = ref('');
watch(keyword, value => { if (!value.trim()) appliedKeyword.value = ''; });
const normalize = (value: string) => value.trim().normalize('NFKC').toLowerCase();
function illustrationFor(courseId: string, version: number | null) {
  return illustratedCourses.find(item => item.plan.course === courseId && (version ?? 0) >= item.plan.version);
}
const illustrationOrder = (item: ReturnType<typeof illustrationFor>) =>
  item ? illustratedCourses.indexOf(item) : illustratedCourses.length;
const cards = computed(() => {
  const demoCards = (demoError.value ? [] : demos.value ?? []).map(demo => ({
    id: demo.topic, demo, course: undefined, title: demo.title, goal: '', version: demo.version,
    illustration: illustrationFor(demo.course_id, demo.version),
  }));
  const personalCards = courses.value
    .filter(course => (demos.value === null && !demoError.value) || course.om_classroom_title)
    .map(course => {
      const illustration = illustrationFor(course.course_id, course.head_version);
      return {
        id: course.course_id, demo: undefined, course,
        title: illustration?.title ?? course.om_classroom_title ?? course.original_goal,
        goal: course.original_goal, version: illustration?.plan.version ?? course.head_version, illustration,
      };
    });
  return [...demoCards, ...personalCards]
    .sort((a, b) => illustrationOrder(a.illustration) - illustrationOrder(b.illustration));
});
const matches = computed(() => cards.value.filter(({goal, illustration, title}) => {
  const term = appliedKeyword.value;
  return normalize(title).includes(term) || normalize(goal).includes(term) ||
    illustration?.keywords.some(alias => term.includes(alias));
}));
const visibleCards = computed(() => matches.value.length ? matches.value : cards.value);
function openCard(card: typeof cards.value[number]): void {
  if (card.demo) { emit('demo', card.demo.course_id); return; }
  const course = card.course;
  if (!course) return;
  const operation = readStored<string>(`edumind:free:operation:${owner.value}:${course.course_id}`) ?? '';
  if (card.illustration || course.om_classroom_title) emit('classroom', course.course_id, operation);
  else emit('open', course.course_id, operation);
}
watch(() => props.active, value => { if (value) void initialize(); });
onMounted(initialize); onBeforeUnmount(() => { epoch += 1; controller.abort(); });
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
        <div class="goal-footer">
          <details
            v-if="!omEnabled"
            class="goal-preferences"
          >
            <summary>学习偏好（可选）</summary>
            <label for="code-language">代码语言</label>
            <select
              id="code-language"
              v-model="language"
              :disabled="busy"
            >
              <option value="c">
                C 语言
              </option>
              <option value="">
                不指定代码语言
              </option>
            </select>
          </details>
          <button
            class="primary"
            type="submit"
            :disabled="busy || loading || !goal.trim()"
          >
            {{ busy ? '正在确认请求…' : omEnabled ? '生成我的课程' : canGenerate ? '组织我的课程' : '保存学习目标' }}
          </button>
        </div>
        <p
          v-if="!canGenerate"
          class="goal-mode"
        >
          {{ generationAvailable ? '当前仅开放签核课程，目标仍可保留。' : '课程生成暂停，可继续学习已有课程。' }}
        </p>
        <p
          v-if="error"
          class="home-error"
          :role="omEnabled || generationAvailable ? 'alert' : 'status'"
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
          <h3>{{ recent.cue >= 0 ? (recent.demo ? recent.name : recentPlan?.title) : '上次打开 · '+recent.name }}</h3>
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
          打开签核课程目录
        </button>
      </div>
      <form
        v-if="cards.length"
        class="course-search"
        role="search"
        aria-label="查找已加载的课程"
        @submit.prevent="appliedKeyword = normalize(keyword)"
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
        v-else-if="!loading && !demoError && !cards.length"
        kind="empty"
        :detail="demos === null ? '还没有自由课程。你的第一门课程会从这里继续。' : '暂无完整可学的课程。'"
      />
      <WorkspaceState
        v-if="demoError"
        kind="error"
        detail="暂时无法读取课程。"
        retry
        @retry="initialize"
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
          <div
            v-if="card.illustration"
            class="course-preview"
          >
            <StackPlates
              v-if="card.illustration.kind === 'stack'"
              :cue="plateCue"
              :animate="false"
            />
            <figure
              v-else
              class="search-preview"
              role="img"
              aria-label="升序数组 [2, 5, 8, 12, 16]，候选下标 0 到 1"
            >
              <figcaption><span>目标 <b>5</b></span><span>候选区间 <b>[0,1]</b></span></figcaption>
              <div class="preview-array">
                <div
                  v-for="(value, index) in binaryValues"
                  :key="value"
                  :class="{ candidate: index < 2 }"
                >
                  <strong>{{ value }}</strong>
                  <small>[{{ index }}]</small>
                </div>
              </div>
            </figure>
          </div>
          <div class="course-details">
            <small class="course-state">{{ card.demo ? '可学习' : 'AI 生成草稿 · 未签核' }} · {{ card.course?.om_classroom_title ? '可播放' : card.version === null ? '尚无可学场景' : `v${card.version}` }}</small>
            <h3>{{ card.title }}</h3>
            <p v-if="card.illustration">
              {{ card.illustration?.plan.goal ?? card.goal }}
            </p>
            <button
              :class="card.demo || card.illustration || card.course?.om_classroom_title ? 'primary' : 'secondary'"
              type="button"
              @click="openCard(card)"
            >
              {{ card.demo || card.illustration || card.course?.om_classroom_title ? '进入课堂' : '继续学习 →' }}
            </button>
          </div>
        </article>
      </div>
      <button
        v-if="cursor && (demos === null || omEnabled)"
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

.course-search { display:flex; gap:7px; max-width:375px; }
.course-search input { flex:1; width:0; min-width:0; padding:7px 10px; }
.course-search button { flex:none; }
.learning-home .search-feedback { margin-top:7px; }
.course-cards { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; margin-top:10px; }
.course-card { display:flex; flex-direction:column; padding:10px; }
.course-preview { display:grid; place-items:center; height:172px; border:1px solid var(--line); border-radius:9px; background:#edf2fa; }
.course-preview :deep(.plates) { display:grid; place-items:center; width:100%; height:100%; padding:0; border:0; background:transparent; }
.course-preview :deep(.plates figcaption) { display:none; }
.course-preview :deep(.plates svg) { width:min(365px,100%); max-height:160px; }
.search-preview { width:min(350px,100%); margin:0; padding:0 12px; font-family:ui-monospace,monospace; }
.search-preview figcaption { display:flex; flex-wrap:wrap; justify-content:space-between; gap:4px 8px; font-size:12px; }
.preview-array { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:5px; margin-top:9px; text-align:center; }
.preview-array strong { display:grid; place-items:center; min-height:44px; border:1px solid #ced8e8; border-radius:6px; background:#e5eaf2; color:#536078; font-size:22px; }
.preview-array .candidate strong { border-color:#4d63bc; background:#fff; color:var(--ink); }
.preview-array small { display:block; margin-top:4px; color:var(--muted); }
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
</style>
