<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { ensureCatalogSession, loadCatalog, type CatalogListing } from '../api/catalog';
import { createCourse, listCourses, readCourse, readManifest, readScene, FreeCourseError, readStored, writeStored, type CourseSummary, type CreatedCourse, type CreateCourse } from '../api/freeCourses';
import { bookmarkIndex, readBookmark, saveBookmark } from '../lessons/bookmark';
import { bindClassroom, planFor } from '../lessons/registry';
import WorkspaceState from './WorkspaceState.vue';
const props = withDefaults(defineProps<{ mode: 'catalog_only' | 'dynamic'; active?: boolean; suggestedGoal?:string }>(), {active:true,suggestedGoal:''});
const emit = defineEmits<{ open: [course: string, operation: string]; classroom: [course: string, operation: string,resume?:boolean]; manage:[course:string,operation:string]; catalog: [];clearSuggestion:[] }>();
const goal = ref(''); const language = ref<'c' | ''>('c'); const owner = ref('');
const loading = ref(true); const busy = ref(false); const error = ref(''); const listError = ref('');
const courses = ref<CourseSummary[]>([]); const cursor = ref<string | null>(null); const catalog = ref<CatalogListing>();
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
  if (!saved) return;
  let accessibleName: string | undefined;
  try {
    const course = await readCourse(saved.course, controller.signal);
    accessibleName = course.original_goal;
    const plan = planFor(saved.course);
    const index = bookmarkIndex(saved, saved.course);
    let cue = -1;
    let canOpenLesson = false;
    if (plan && course.head && course.head.version >= plan.version) {
      const manifest = await readManifest(saved.course,plan.version,controller.signal);
      if (manifest.scenes.some(item=>item.scene_id===plan.scene && item.scene_version_id===plan.sceneVersion)) {
        const projection = await readScene(saved.course,plan.version,plan.scene,controller.signal);
        canOpenLesson = Boolean(bindClassroom(projection));
        if (canOpenLesson) cue = index;
      }
    }
    if (token === epoch) recent.value = {course:saved.course,name:course.original_goal,cue,canOpenLesson};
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
  const op = readStored<string>(`edumind:free:operation:${owner.value}:${entry.course}`) ?? '';
  if (entry.canOpenLesson) emit('classroom',entry.course,op,entry.cue >= 0);
  else if (planFor(entry.course)) emit('manage',entry.course,op);
  else emit('open',entry.course,op);
}
let epoch = 0; const controller = new AbortController();
type Pending = { signature: string; key: string; body: CreateCourse; receipt?: CreatedCourse };
watch([goal, language], () => { if (owner.value) writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value, language: language.value }); });
async function initialize(): Promise<void> {
  const token = ++epoch; loading.value = true; listError.value = ''; recent.value = undefined; recentError.value = '';
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (owner.value !== session.owner) { courses.value = []; cursor.value = null; goal.value = ''; owner.value = session.owner; const saved = readStored<{goal: string; language: string}>(`edumind:free:goal:${owner.value}`); if (saved && typeof saved.goal === 'string') { goal.value = saved.goal; language.value = saved.language === '' ? '' : 'c'; } }
    const results = await Promise.allSettled([listCourses('', controller.signal), loadCatalog(), loadRecent(token)]);
    if (token !== epoch) return;
    const [drafts, signed] = results;
    if (drafts.status === 'fulfilled') { courses.value = drafts.value.items; cursor.value = drafts.value.next_cursor; } else listError.value = '暂时无法读取草稿记录。重新读取不会生成。';
    if (signed.status === 'fulfilled') catalog.value = signed.value; else listError.value += ' 签核目录未能读取。';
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
  if (busy.value || !goal.value.trim() || goal.value.trim().length > 4000) return;
  if (props.mode !== 'dynamic') { error.value = '当前只开放签核课程，目标已保留。'; return; }
  busy.value = true; error.value = ''; const token = epoch;
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (session.owner !== owner.value) { error.value = '学习身份已变化，请重新读取后提交。'; courses.value = []; return; }
    const body: CreateCourse = { goal: goal.value.trim(), teaching_language: 'zh-CN', code_language: language.value === 'c' ? 'c' : null };
    const signature = JSON.stringify(body); const key = `edumind:free:create:${owner.value}`;
    let pending = readStored<Pending>(key);
    if (!pending || pending.signature !== signature || typeof pending.key !== 'string') pending = { signature, body, key: crypto.randomUUID() };
    writeStored(key, pending);
    const receipt = pending.receipt ?? await createCourse(pending.body, session.csrf, pending.key);
    if (token !== epoch) return;
    pending.receipt = receipt; writeStored(key, pending); writeStored(`edumind:free:operation:${owner.value}:${receipt.course_id}`, receipt.operation_id);
    emit('open', receipt.course_id, receipt.operation_id);
  } catch (failure) { if (token === epoch) error.value = failure instanceof Error ? failure.message : '请求未能确认，输入已保留。'; }
  finally { if (token === epoch) busy.value = false; }
}
function hasClassroom(course: CourseSummary): boolean {
  const plan = planFor(course.course_id);
  return Boolean(plan && (course.head_version ?? 0) >= plan.version);
}
function openCourse(course: CourseSummary): void {
  const operation = readStored<string>(`edumind:free:operation:${owner.value}:${course.course_id}`) ?? '';
  if (hasClassroom(course)) emit('classroom', course.course_id, operation);
  else emit('open', course.course_id, operation);
}
watch(() => props.active, value => { if (value) void initialize(); });
onMounted(initialize); onBeforeUnmount(() => { epoch += 1; controller.abort(); });
</script>
<template>
  <main class="learning-home page-view">
    <p class="page-eyebrow">
      从一个真实问题开始
    </p><h1>今天，你想弄懂什么？</h1><p class="page-lead">
      说说你的目标。无需先选知识点，也不用填写一张画像问卷。
    </p>
    <section
      v-if="suggestedGoal"
      class="surface"
      aria-label="待确认节点目标"
    >
      <h2>从图谱带来的目标</h2><p>{{ suggestedGoal }}</p><p>仅在确认后放入输入框；已有输入将被替换，课程与生成不会自动开始。</p><button
        class="secondary"
        type="button"
        @click="goal = suggestedGoal; emit('clearSuggestion')"
      >
        确认替换目标输入
      </button><button
        class="secondary"
        type="button"
        @click="emit('clearSuggestion')"
      >
        保留原输入
      </button>
    </section>
    <form
      class="goal-card surface"
      @submit.prevent="start"
    >
      <label for="learning-goal">这次学习的目标</label>
      <textarea
        id="learning-goal"
        v-model="goal"
        rows="3"
        maxlength="4000"
        placeholder="例如：我懂 C 的基础语法，想看明白链表头插法的指针变化"
        :readonly="busy"
      />
      <details>
        <summary>学习偏好（可选）</summary><label for="code-language">代码语言</label><select
          id="code-language"
          v-model="language"
          :disabled="busy"
        >
          <option value="c">
            C 语言
          </option><option value="">
            不指定代码语言
          </option>
        </select><p>只使用你提供的信息，未提供的学情保持未知。</p>
      </details>
      <div class="goal-footer">
        <small>{{ mode === 'catalog_only' ? '当前仅开放签核课程，目标仍可保留。' : 'AI 草稿可能有误；第一节就绪即可开始。' }}</small><button
          class="primary"
          type="submit"
          :disabled="busy || loading || !goal.trim()"
        >
          {{ busy ? '正在确认请求…' : '组织我的课程 →' }}
        </button>
      </div>
      <p
        v-if="error"
        role="alert"
      >
        {{ error }}
      </p>
    </form>
    <section v-if="recent || recentError" class="surface" aria-label="继续学习">
      <h2>继续学习</h2>
      <template v-if="recent">
        <h3>{{ recent.cue >= 0 ? recentPlan?.title : '上次打开 · '+recent.name }}</h3>
        <p v-if="recent.cue >= 0">{{ recentRound }}</p>
        <p v-else>仅有课程记录，将重新打开课程。</p>
        <button class="primary" type="button" @click="resumeRecent">{{ recent.cue >= 0 ? '继续学习' : '再次打开' }}</button>
      </template>
      <p v-else role="status">{{ recentError }}</p>
    </section>
    <section aria-labelledby="continue-title">
      <div class="section-heading">
        <h2 id="continue-title">
          {{ recent ? '已有课程' : '继续你的学习' }}
        </h2><button
          class="secondary"
          type="button"
          :disabled="loading"
          @click="initialize"
        >
          重新读取
        </button>
      </div>
      <WorkspaceState
        v-if="loading && !courses.length"
        kind="loading"
        detail="正在读取自己的课程记录。"
      />
      <WorkspaceState
        v-if="listError"
        kind="error"
        :detail="listError"
      />
      <WorkspaceState
        v-else-if="!loading && !courses.length"
        kind="empty"
        detail="还没有自由课程。你的第一门课程会从这里继续。"
      />
      <div class="course-cards">
        <article
          v-for="course in courses"
          :key="course.course_id"
          class="surface"
        >
          <span class="badge warning">AI 生成草稿 · 未签核</span><h3>{{ course.original_goal }}</h3><p>生成版本：{{ course.head_version === null ? '尚无可学场景' : `v${course.head_version}` }}</p><p v-if="hasClassroom(course)">{{ planFor(course.course_id)?.title }} · {{ planFor(course.course_id)?.goal }}</p><p v-else>学习进度：尚未提供课程内进度，打开后恢复本机阅读位置。</p><button
            class="secondary"
            type="button"
            @click="openCourse(course)"
          >
            {{ hasClassroom(course) ? '进入课堂' : '继续学习 →' }}
          </button>
        </article>
      </div>
      <button
        v-if="cursor"
        class="secondary"
        type="button"
        :disabled="loading"
        @click="more"
      >
        读取更多课程
      </button>
    </section>
    <section aria-labelledby="catalog-title">
      <div class="section-heading">
        <h2 id="catalog-title">
          已有签核课程
        </h2><button
          class="secondary"
          type="button"
          @click="$emit('catalog')"
        >
          打开签核目录
        </button>
      </div>
      <WorkspaceState
        v-if="catalog?.status === 'not_ready' || catalog?.releases.length === 0"
        kind="empty"
        detail="还没有可用的签核课程。"
      />
      <div class="course-cards">
        <article
          v-for="release in catalog?.releases"
          :key="release.id"
          class="surface"
        >
          <span class="badge">签核课程 · {{ release.version }}</span><h3>{{ release.package_id }}</h3><p>{{ release.nodes.map(n => n.name).join('、') }}</p><p>{{ release.nodes.length }} 个可学习知识点</p><button
            class="secondary"
            type="button"
            @click="$emit('catalog')"
          >
            查看此目录
          </button>
        </article>
      </div>
    </section>
  </main>
</template>
