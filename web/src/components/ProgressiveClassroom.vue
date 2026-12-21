<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { FreeCourseError, type GeneratedClassroom } from '../api/freeCourses';
import { readClassroomProgress, type ClassroomProgress } from '../api/courseGenerationJobs';
import { generationFailureMessages, generationLabels, generationPhases } from '../lessons/generationStatus';
import CourseClassroomPlayer from './CourseClassroomPlayer.vue';
import WorkspaceState from './WorkspaceState.vue';

const props = defineProps<{ initial: ClassroomProgress; owner: string }>();
const emit = defineEmits<{ home: [] }>();
const current = shallowRef(props.initial);
const index = ref(0);
const directory = ref(false);
const autoPlay = ref(false);
const readError = ref('');
const forbidden = ref(false);
const abort = new AbortController();
let timer: ReturnType<typeof setTimeout> | undefined;
let reading = false;

const job = computed(() => current.value.job);
const artifact = computed(() => current.value.classroom);
const outlines = computed(() => job.value.progress?.scenes ?? []);
const ready = computed(() => artifact.value?.scenes ?? []);
const selected = computed(() => outlines.value[index.value]);
const active = computed(() => ['queued', 'running'].includes(job.value.status));
const title = computed(() => artifact.value?.title ?? job.value.goal);
const failure = computed(() => generationFailureMessages[job.value.error_code ?? ''] ?? '课程生成未能完成。');
const displayed = shallowRef<GeneratedClassroom>();
function showScene() {
  const scene = ready.value[index.value];
  const plan = artifact.value;
  if (!scene || !plan) { displayed.value = undefined; return; }
  // Once admitted, scene versions are immutable. Keep the same iframe and
  // scene object while polling updates the rest of the course.
  if (displayed.value?.scenes?.[0]?.id === scene.id) return;
  displayed.value = { title: plan.title, language_directive: plan.language_directive,
    outlines: [plan.outlines![index.value]!], scenes: [scene] };
}
watch([ready, index], showScene, { immediate: true });
function stateAt(order: number) {
  if (order <= ready.value.length) return order === index.value + 1 ? '正在学习' : '已就绪';
  if (job.value.progress?.issues?.some(issue => issue.order === order)) return '暂不支持';
  if (job.value.progress?.scene_order === order) return job.value.status === 'failed' ? '生成失败' : '生成中';
  return '等待生成';
}
function selectScene(next: number, play = false) {
  if (next < 0 || next >= outlines.value.length || next === index.value) return;
  autoPlay.value = play;
  index.value = next;
}
function sceneFinished() {
  if (ready.value[index.value]?.type === 'slide') selectScene(index.value + 1, true);
}

function acceptProgress(latest: ClassroomProgress) {
  if (latest.job.job_id !== job.value.job_id
    || (artifact.value && JSON.stringify(latest.classroom?.outlines) !== JSON.stringify(artifact.value.outlines))
    || ready.value.some((scene, i) => JSON.stringify(latest.classroom?.scenes?.[i]) !== JSON.stringify(scene))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  current.value = latest;
}
async function refresh() {
  if (reading || abort.signal.aborted) return;
  clearTimeout(timer);
  reading = true;
  readError.value = '';
  try {
    const latest = await readClassroomProgress(job.value.course_id, abort.signal);
    if (abort.signal.aborted) return;
    acceptProgress(latest);
  } catch (error) {
    if (abort.signal.aborted) return;
    forbidden.value = error instanceof FreeCourseError && [401, 403, 404].includes(error.status);
    readError.value = forbidden.value ? '课程不存在，或当前身份无权访问。' : '暂时无法刷新生成进度。';
  } finally {
    reading = false;
    if (!abort.signal.aborted && active.value && !readError.value) timer = setTimeout(refresh, 1000);
  }
}
onMounted(() => { if (active.value) timer = setTimeout(refresh, 1000); });
onBeforeUnmount(() => { clearTimeout(timer); abort.abort(); });
</script>

<template>
  <main class="progressive-classroom" @click.self="directory = false">
    <WorkspaceState
      v-if="forbidden"
      kind="forbidden"
      :detail="readError"
    />
    <template v-else>
      <header class="progressive-header" @click.self="directory = false">
        <button type="button" class="secondary" aria-label="返回我的学习" @click="emit('home')">←</button>
        <div class="course-title">
          <h1>{{ title }}</h1>
          <p role="status">{{ generationLabels[job.status] }} · 已完成 {{ ready.length }} / {{ outlines.length }} 幕</p>
        </div>
        <button type="button" class="secondary" aria-label="场景" :aria-expanded="directory" @click="directory = !directory">目录</button>
      </header>
      <div v-if="job.status === 'failed'" role="alert" class="generation-notice">
        <span v-if="job.progress?.scene_order">第 {{ job.progress.scene_order }} 幕「{{ outlines[job.progress.scene_order - 1]?.title }}」停止。 </span>{{ failure }}
      </div>
      <div v-if="readError" role="alert" class="generation-notice">
        {{ readError }} <button type="button" class="secondary" @click="refresh">重新读取</button>
      </div>
      <div class="progressive-stage" @click="directory = false">
        <CourseClassroomPlayer
          v-if="displayed"
          :key="displayed.scenes?.[0]?.id"
          :artifact="displayed"
          single-scene
          :auto-play="autoPlay"
          @finished="sceneFinished"
          @interact="directory = false"
        />
        <div v-else class="preparing-scene" role="status">
          <h2>{{ selected?.title ?? '正在规划课程大纲' }}</h2>
          <p>{{ selected ? stateAt(selected.order) : generationLabels[job.status] }}</p>
          <p v-if="active && job.stage">{{ generationPhases[job.stage] }}</p>
        </div>
        <nav v-if="directory" aria-label="场景目录" class="progressive-directory" @click.stop>
          <h2>场景</h2>
          <p v-if="!outlines.length">正在准备大纲</p>
          <ol>
            <li v-for="scene in outlines" :key="scene.id">
              <button type="button" :aria-current="index + 1 === scene.order ? 'step' : undefined" @click="selectScene(scene.order - 1)">
                <span>{{ scene.order }}. {{ scene.title }}</span>
                <small>{{ stateAt(scene.order) }}</small>
              </button>
            </li>
          </ol>
        </nav>
      </div>
      <footer class="progressive-navigation">
        <button type="button" class="secondary" :disabled="index === 0" @click="selectScene(index - 1)">上一页</button>
        <span>{{ outlines.length ? index + 1 : 0 }} / {{ outlines.length }}</span>
        <button type="button" class="secondary" :disabled="index + 1 >= outlines.length" @click="selectScene(index + 1)">下一页</button>
      </footer>
    </template>
  </main>
</template>

<style scoped>
.progressive-classroom { display: flex; flex-direction: column; min-height: calc(100dvh - 32px); gap: 8px; }
.progressive-header { display: flex; align-items: center; gap: 12px; padding: 8px; }
.course-title { flex: 1; min-width: 0; }
.course-title h1 { font-size: 18px; margin: 0; overflow-wrap: anywhere; }
.course-title p { margin: 2px 0 0; color: #64748b; font-size: 13px; }
.progressive-stage { position: relative; isolation: isolate; flex: 1; min-height: 380px; display: flex; }
.progressive-stage :deep(.course-classroom-player) { flex: 1; min-height: 380px; height: max(380px, calc(100dvh - 152px)); }
.preparing-scene { display: grid; align-content: center; justify-items: center; text-align: center; width: 100%; padding: 24px; background: white; border: 1px solid var(--line); border-radius: 10px; }
.preparing-scene h2 { font-size: 22px; }
.progressive-directory { position: absolute; z-index: 2; inset: 0 0 0 auto; width: min(320px, 100%); background: white; border: 1px solid var(--line); box-shadow: -6px 0 24px #0f172a18; overflow: auto; }
.progressive-directory h2 { padding: 16px; margin: 0; font-size: 16px; border-bottom: 1px solid var(--line); }
.progressive-directory ol { list-style: none; margin: 0; padding: 8px; }
.progressive-directory button { display: flex; flex-direction: column; gap: 3px; width: 100%; text-align: left; padding: 10px; background: white; border: 0; border-radius: 6px; color: #334155; cursor: pointer; }
.progressive-directory button[aria-current] { background: var(--accent-soft, #e0e7ff); color: var(--accent-dark, #3730a3); }
.progressive-directory small { color: #64748b; }
.generation-notice { padding: 8px 12px; background: #fff7ed; color: #9a3412; }
.progressive-navigation { display: flex; align-items: center; justify-content: space-between; padding: 4px 8px; }
</style>
