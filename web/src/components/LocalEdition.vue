<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import type { GeneratedClassroom } from '../api/freeCourses';
import type { HandoutDraft } from '../api/courseGenerationJobs';
import type { LessonView } from './LessonTabs.vue';
import GeneratedCourseNav from './GeneratedCourseNav.vue';
import CourseClassroomPlayer from './CourseClassroomPlayer.vue';
import CourseHandout from './CourseHandout.vue';

const props = defineProps<{ release: string; owner: string }>();
defineEmits<{ back: [] }>();
const labels = { single: '单选题', multiple: '多选题', judge: '判断题', fill: '填空题', essay: '简答题' };
type Question = { kind: keyof typeof labels; prompt: string; options?: { id: string; label: string }[] };
type Edition = { artifact: GeneratedClassroom; draft: HandoutDraft; questions: Question[] };
type Feedback = { status: string; expected: string; explanation: string };

const url = '/api/local-editions/' + encodeURIComponent(props.release);
const controller = new AbortController();
const edition = shallowRef<Edition>();
const view = ref<LessonView>('classroom');
const answers = ref<(string | string[])[]>([]);
const results = shallowRef<Feedback[]>();
const busy = ref(false);
const error = ref('');
const completed = computed(() => answers.value.filter(a => typeof a === 'string' ? a.trim() : a.length).length);
const paper = ref<HTMLElement>();

// Public editions have immutable release IDs. Keep self-tests out of private records.
const storageKey = 'edumind:local-quiz:' + props.owner + ':' + props.release;
const saveNotice = ref('');
function restore(questions: Question[]) {
  try {
    const raw = sessionStorage.getItem(storageKey);
    if (!raw) return;
    const values: unknown = JSON.parse(raw);
    if (!Array.isArray(values) || values.length !== questions.length) return;
    const valid = questions.every((q, i) => {
      const value: unknown = values[i];
      const choice = (id: unknown) => q.options?.some(opt => opt.id === id);
      if (q.kind === 'multiple') {
        return Array.isArray(value) && value.length === new Set(value).size && value.every(choice);
      }
      return typeof value === 'string' && (q.options ? !value || choice(value) : value.length <= 4096);
    });
    if (valid) answers.value = values;
  } catch {
    saveNotice.value = '无法恢复本标签页的草稿。';
  }
}

watch([answers, results], () => {
  if (!edition.value) return;
  try {
    if (results.value || !completed.value) {
      sessionStorage.removeItem(storageKey);
      saveNotice.value = '';
    } else {
      sessionStorage.setItem(storageKey, JSON.stringify(answers.value));
      saveNotice.value = '草稿已保存到本标签页';
    }
  } catch {
    saveNotice.value = results.value ? '未能清除本地草稿。' : '无法暂存，离开页面前请提交。';
  }
}, { deep: true });

function reset() {
  results.value = undefined;
  answers.value = edition.value?.questions.map(q => q.kind === 'multiple' ? [] : '') ?? [];
  error.value = '';
  if (paper.value) paper.value.scrollTop = 0;
}

onMounted(async () => {
  try {
    const response = await fetch(url, { signal: controller.signal, credentials: 'omit', cache: 'no-store' });
    if (!response.ok) throw new Error();
    const content: Edition = await response.json();
    edition.value = content;
    reset();
    restore(content.questions);
  } catch {
    error.value = '暂时无法打开这门共享课程，请返回课程列表。';
  }
});
onBeforeUnmount(() => controller.abort());

async function submit() {
  if (!edition.value || busy.value || results.value || !completed.value) return;
  const data = edition.value.questions.map((q, i) => {
    const value = answers.value[i];
    return q.options && typeof value === 'string' ? (value ? [value] : []) : value;
  });
  busy.value = true;
  error.value = '';
  try {
    const response = await fetch(url + '/submit', {
      method: 'POST', signal: controller.signal, credentials: 'omit',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    });
    if (!response.ok) throw new Error();
    results.value = await response.json();
    if (paper.value) paper.value.scrollTop = 0;
  } catch {
    error.value = '暂时无法读取解析，请重新提交。';
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <main class="edition">
    <header>
      <button
        type="button"
        aria-label="返回共享课程"
        @click="$emit('back')"
      >
        ←
      </button>
      <strong :title="edition?.artifact.title">{{ edition?.artifact.title ?? '共享课程' }}</strong>
      <GeneratedCourseNav
        v-if="edition"
        :view="view"
        @select="view = $event"
      />
    </header>
    <p
      v-if="!edition"
      role="status"
    >
      {{ error || '正在打开课堂…' }}
    </p>
    <CourseClassroomPlayer
      v-else-if="view === 'classroom'"
      :artifact="edition.artifact"
    />
    <CourseHandout
      v-else-if="view === 'reading'"
      owner=""
      :course="release"
      :title="edition.artifact.title"
      :artifact="edition.artifact"
      :verified-handout="{ course_id: release, status: 'ready', retry_available: false, error: null, draft: edition.draft }"
    />
    <section
      v-else
      ref="paper"
      class="practice"
    >
      <form @submit.prevent="submit">
        <h2>基础知识测验</h2>
        <p>共 {{ edition.questions.length }} 道题 · 草稿仅保留在本标签页，提交后清除。</p>
        <fieldset
          v-for="(q, i) in edition.questions"
          :key="i"
          :disabled="busy || !!results"
        >
          <legend>{{ i + 1 }} · {{ labels[q.kind] }}</legend>
          <h3>{{ q.prompt }}</h3>
          <template v-if="q.options">
            <label
              v-for="opt in q.options"
              :key="opt.id"
            >
              <input
                v-model="answers[i]"
                :name="'question-' + i"
                :type="q.kind === 'multiple' ? 'checkbox' : 'radio'"
                :value="opt.id"
              >
              {{ opt.label }}
            </label>
          </template>
          <textarea
            v-else
            v-model="answers[i]"
            :aria-label="'第 ' + (i + 1) + ' 题答案'"
            :rows="q.kind === 'essay' ? 5 : 2"
            maxlength="4096"
            placeholder="填写你的答案"
          />
          <div
            v-if="results"
            class="review"
          >
            <strong>{{ results[i].status }}</strong>
            <p>参考答案　{{ results[i].expected }}</p>
            <p>解析　{{ results[i].explanation }}</p>
          </div>
        </fieldset>
        <footer>
          <span v-if="saveNotice" role="status">{{ saveNotice }}</span>
          <span role="status">{{ error || (results ? '已提交' : '已完成 ' + completed + ' / ' + edition.questions.length) }}</span>
          <button
            v-if="results"
            type="button"
            @click="reset"
          >
            重新练习
          </button>
          <button
            v-else
            type="submit"
            :disabled="!completed || busy"
          >
            {{ busy ? '提交中…' : '提交' }}
          </button>
        </footer>
      </form>
    </section>
  </main>
</template>

<style scoped>
.edition { display:flex; flex-direction:column; height:100dvh; background:white; color:var(--ink); }
header,footer { display:flex; align-items:center; flex-wrap:wrap; gap:12px; padding:12px 18px; background:white; }
header strong { flex:1 1 10rem; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
button { padding:8px 14px; background:white; border:1px solid var(--line); border-radius:9px; color:inherit; }
.edition :deep(.course-classroom-player) { flex:1; min-height:0; }
.practice { overflow:auto; flex:1; background:#f6f8fc; }
form { max-width:840px; margin:18px auto; padding:12px clamp(16px,4vw,42px) 0; background:white; border-radius:16px; }
fieldset { margin:28px 0; border:0; border-bottom:1px solid var(--line); padding:0 0 24px; min-width:0; }
legend,form>p { color:var(--muted); }
h3,p { white-space:pre-wrap; overflow-wrap:anywhere; line-height:1.65; }
label,textarea { display:block; width:100%; box-sizing:border-box; margin:8px 0; padding:12px; border:1px solid var(--line); border-radius:9px; }
label:has(:checked),.review { background:#eef3ff; }
.review { padding:16px; margin-top:16px; border-radius:12px; }
footer { position:sticky; bottom:0; justify-content:space-between; border-top:1px solid var(--line); }
footer button { color:white; background:var(--accent); padding:10px 28px; }
button:disabled { opacity:.5; }
</style>
