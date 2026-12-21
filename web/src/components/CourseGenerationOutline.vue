<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { ensureCatalogSession } from '../api/catalog';
import { FreeCourseError } from '../api/freeCourses';
import { generationJobStages, readCourseGenerationJob, resumeCourseGenerationJob, type CourseGenerationJob } from '../api/courseGenerationJobs';
import WorkspaceState from './WorkspaceState.vue';

const props = defineProps<{ initialJob: CourseGenerationJob }>();
const emit = defineEmits<{ home: []; play: [] }>();
const job = ref(props.initialJob);
const readError = ref<'error' | 'forbidden' | ''>('');
const abort = new AbortController();
const resuming = ref(false);
const resumeError = ref('');
let resumeKey = '';
let timer: ReturnType<typeof setTimeout> | undefined;

const phases = {
  outline: '规划课程大纲',
  'scene-content': '生成课堂画面',
  'scene-actions': '编排讲解与动作',
  assembly: '组装课堂',
};
const labels = { queued: '排队中', running: '生成中', succeeded: '课堂已就绪', failed: '生成失败' };
const failureMessages: Record<string, string> = {
  INTERRUPTED: '生成过程中断，请返回首页重新提交目标。',
  GENERATION_TIMEOUT: '生成超时，请返回首页重试。',
  PROVIDER_RATE_LIMITED: '模型服务请求过多，请稍后重试。',
  PROVIDER_TIMEOUT: '模型服务响应超时，请稍后重试。',
  PROVIDER_TEMPORARILY_UNAVAILABLE: '模型服务暂时不可用，请稍后重试。',
  PROVIDER_CONFIGURATION_MISSING: '模型服务尚未配置。',
  PROVIDER_AUTHENTICATION_FAILED: '模型服务认证失败。',
  PROVIDER_INVALID_TARGET: '当前模型服务地址不可用，请检查服务端配置。',
  PROVIDER_CAPABILITY_UNAVAILABLE: '当前模型服务无法处理此生成任务。',
  PROVIDER_INVALID_OUTPUT: '模型返回的内容未通过格式检查。',
  ENGINE_UNAVAILABLE: '课堂引擎暂时不可用。',
  ENGINE_EXITED: '课堂引擎意外退出。',
  ENGINE_PROTOCOL_ERROR: '课堂引擎返回的进度信息无效。',
  ENGINE_REJECTED_OUTPUT: '课堂引擎未能组装模型返回的内容。',
  SIMULATION_HTML_INVALID: '旧版校验拒绝了这幕仿真 HTML，记录里没有具体失败项。',
  SIMULATION_HTML_INCOMPLETE: '仿真 HTML 缺失，或在标签、注释或脚本结束前中断。',
  SIMULATION_INLINE_SCRIPT_MISSING: '仿真 HTML 缺少可在沙箱运行的内联脚本或事件处理。',
  SIMULATION_JS_SYNTAX_ERROR: '仿真 HTML 的内联 JavaScript 有语法错误。',
  SIMULATION_OUTPUT_TRUNCATED: '模型回复达到输出长度上限，仿真 HTML 尚未输出完整。',
  SIMULATION_SCRIPT_IMPORT_UNSUPPORTED: '仿真脚本导入了其他资源，课堂沙箱需要自包含脚本。',
  SIMULATION_HTML_LIMIT_EXCEEDED: '仿真的元素标识或内联事件处理数量超过限制。',
  SIMULATION_CONFIG_MISSING: '模型返回的内容缺少互动仿真配置。',
  SIMULATION_CONFIG_INVALID: '互动仿真配置的格式无法读取。',
  SIMULATION_VARIABLE_INVALID: '互动仿真的变量范围、默认值或选项无效。',
  SIMULATION_PRESET_INVALID: '互动仿真的预设引用了未知变量或无效取值。',
  SIMULATION_COMPARISON_INVALID: '互动仿真的对比结果与变量或选项不匹配。',
  ARTIFACT_REJECTED: '课件未通过播放检查。',
  UNSUPPORTED_SCENE_TYPE: '当前播放器暂不支持这个场景类型。',
  MODEL_BUDGET_EXHAUSTED: '本次模型调用额度已用完。',
  MODEL_INPUT_BUDGET_EXHAUSTED: '下一步的提示词会超过本次输入预算。',
  GENERATION_FAILED: '课程生成遇到内部错误，请稍后重试。',
};
const errorMessage = computed(() => failureMessages[job.value.error_code ?? ''] ?? '暂时无法完成这门课程，请稍后重试。');
const current = computed(() => job.value.stage ? generationJobStages.indexOf(job.value.stage) : -1);
const active = computed(() => job.value.status === 'queued' || job.value.status === 'running');
const progress = computed(() => job.value.progress);
const currentScene = computed(() => progress.value?.scenes.find(scene => scene.order === progress.value?.scene_order));
const issues = computed(() => progress.value?.issues ?? []);
const sceneTypes = new Map([['slide', '幻灯片'], ['quiz', '测验'], ['interactive', '互动'], ['pbl', '项目式学习']]);

function schedule() {
  if (!abort.signal.aborted && active.value && !readError.value) timer = setTimeout(refresh, 1000);
}

async function refresh() {
  readError.value = '';
  try {
    const latest = await readCourseGenerationJob(job.value.course_id, abort.signal);
    if (abort.signal.aborted) return;
    if (latest.job_id !== job.value.job_id) throw new FreeCourseError(502, 'INVALID_RESPONSE');
    job.value = latest;
    schedule();
  } catch (error) {
    if (abort.signal.aborted) return;
    readError.value = error instanceof FreeCourseError && [401, 403, 404].includes(error.status) ? 'forbidden' : 'error';
  }
}
async function resume() {
  if (resuming.value) return;
  resuming.value = true;
  resumeError.value = '';
  resumeKey ||= crypto.randomUUID();
  try {
    const { csrf } = await ensureCatalogSession();
    if (abort.signal.aborted) return;
    const latest = await resumeCourseGenerationJob(job.value.course_id, csrf, resumeKey, abort.signal);
    if (abort.signal.aborted) return;
    if (latest.job_id !== job.value.job_id) throw new FreeCourseError(502, 'INVALID_RESPONSE');
    job.value = latest;
    resumeKey = '';
    schedule();
  } catch {
    if (!abort.signal.aborted) resumeError.value = '未能确认是否已继续生成，请重试或刷新查看。';
  } finally {
    resuming.value = false;
  }
}
onMounted(schedule);
onBeforeUnmount(() => {
  clearTimeout(timer);
  abort.abort();
});
</script>

<template>
  <main class="page-view">
    <button
      class="secondary"
      type="button"
      @click="emit('home')"
    >
      ← 我的学习
    </button>
    <h1>课程大纲</h1>
    <WorkspaceState
      v-if="readError === 'forbidden'"
      kind="forbidden"
      detail="课程不存在，或当前身份无权访问。"
    />
    <template v-else>
      <p class="page-lead job-goal">
        {{ job.goal }}
      </p>
      <section
        class="surface"
        aria-label="课程生成进度"
      >
        <h2 aria-live="polite">
          {{ labels[job.status] }}
        </h2>
        <template v-if="progress?.scenes.length">
          <p aria-live="polite">
            已完成 {{ progress.completed }} / {{ progress.scenes.length }} 幕
          </p>
          <ol
            class="job-phases"
            aria-label="计划场景"
          >
            <li
              v-for="scene in progress.scenes"
              :key="scene.id"
              :aria-current="scene.order === currentScene?.order ? 'step' : undefined"
            >
              {{ scene.title }} · {{ sceneTypes.get(scene.type) ?? scene.type }}
              <span v-if="scene.order <= progress.completed">已完成</span>
              <span v-else-if="issues.some(issue => issue.order === scene.order)">缺少支持</span>
              <span v-else-if="scene.order === currentScene?.order">
                {{ job.status === 'failed' ? '停在这里' : job.stage ? phases[job.stage] : '准备中' }}
              </span>
              <span v-else>未开始</span>
            </li>
          </ol>
          <p v-if="active && !currentScene && job.stage">
            {{ phases[job.stage] }}
          </p>
        </template>
        <ol
          v-else
          class="job-phases"
        >
          <li
            v-for="(phase, index) in generationJobStages"
            :key="phase"
            :aria-current="active && index === current ? 'step' : undefined"
          >
            {{ phases[phase] }}
            <span v-if="job.status === 'succeeded' || index < current">已完成</span>
            <span v-else-if="index === current">{{ job.status === 'failed' ? '未完成' : '进行中' }}</span>
          </li>
        </ol>
        <p
          v-if="job.status === 'failed'"
          role="alert"
        >
          <template v-if="currentScene">
            第 {{ currentScene.order }} 幕「{{ currentScene.title }}」{{ job.stage ? phases[job.stage] : '' }}时停止。
          </template>
          {{ errorMessage }}
        </p>
        <p v-if="progress && job.error_code === 'MODEL_BUDGET_EXHAUSTED'">
          已使用 {{ progress.calls_used }} / {{ progress.call_limit }} 次模型请求额度。
        </p>
        <ul
          v-if="issues.length"
          aria-label="大纲兼容性缺口"
        >
          <li
            v-for="issue in issues"
            :key="issue.order + ':' + issue.capability"
          >
            第 {{ issue.order }} 幕「{{ progress?.scenes[issue.order - 1]?.title }}」暂不支持 {{ issue.capability }}
          </li>
        </ul>
        <button
          v-if="job.resume_available"
          class="primary"
          type="button"
          :disabled="resuming"
          @click="resume"
        >
          {{ resuming ? '正在继续生成' : '继续生成' }}
        </button>
        <p
          v-if="resumeError"
          role="alert"
        >
          {{ resumeError }}
        </p>
        <button
          v-if="job.status === 'succeeded'"
          class="primary"
          type="button"
          @click="emit('play')"
        >
          进入课堂
        </button>
      </section>
      <WorkspaceState
        v-if="readError"
        kind="error"
        detail="暂时无法读取生成进度，可以重新读取同一任务。"
        retry
        @retry="refresh"
      />
    </template>
  </main>
</template>

<style scoped>
.job-goal { white-space: pre-wrap; overflow-wrap: anywhere; }
.job-phases { display: grid; gap: 8px; padding-inline-start: 24px; }
.job-phases span { margin-inline-start: 8px; color: var(--muted); }
.job-phases [aria-current="step"] { font-weight: 650; }
</style>
