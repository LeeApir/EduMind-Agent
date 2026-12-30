<script setup lang="ts">
import { automaticHint, pendingHint } from '../lessons/generationStatus';
import { computed, inject, onMounted, onUnmounted, provide, ref, shallowRef, watch } from 'vue';
import { readSession, SessionError } from '../api/auth';
import { prepareBasicQuiz, readBasicQuiz, readQuizReview, type PreparationAction, type QuizStatus } from '../api/basicQuiz';
import { FreeCourseError, readStored, writeStored } from '../api/freeCourses';
import CourseMasterySummary from './CourseMasterySummary.vue';
import BasicQuizPaper from './BasicQuizPaper.vue';
import WorkspaceState from './WorkspaceState.vue';
import type { DraftAccessFailure } from '../lessons/basicQuizDraft';

import { routeLocationKey, routerKey } from 'vue-router';
import { requestHandout, type Handout } from '../api/courseGenerationJobs';
import type { GeneratedClassroom } from '../api/freeCourses';
import { materialContext, type MaterialTarget } from '../lessons/quizMaterials';
import QuizReview from './QuizReview.vue';
import MistakeBookmark from './MistakeBookmark.vue';

const props = defineProps<{ course: string; owner: string; classroom?: GeneratedClassroom | null; readingAvailable?: boolean }>();
const emit = defineEmits<{ material: [target: MaterialTarget, submission: string, question: string] }>();
const route = inject(routeLocationKey, undefined);
const router = inject(routerKey, undefined);
const submission = computed(() => typeof route?.query.submission === 'string' ? route.query.submission : '');
const question = computed(() => typeof route?.query.question === 'string' ? route.query.question : '');
let handout: Promise<Handout> | undefined;
provide(materialContext, {
  course: props.course,
  classroom: props.classroom,
  handout: props.readingAvailable ? () => handout ??= requestHandout(props.course, requestSignal()) : undefined,
  forbidden: () => draftInvalid('forbidden'),
  open: (target, id, focus) => emit('material', target, id, focus),
});
function openReview(focus: string) {
  if (status.value?.state !== 'submitted') return;
  void router?.push({ query: focus ? { submission: status.value.submission, question: focus } : {} });
}
const controller = new AbortController();
const status = shallowRef<QuizStatus>();
const failure = ref<'forbidden' | 'error' | ''>('');
const preparing = ref(false);
const message = ref('');
type Observation = Pick<PreparationAction, 'version' | 'generation'>;
const preparationSlot = `edumind:quiz:prepare:${props.owner}:${props.course}`;
const blockedDispatch = shallowRef(readStored<Observation>(preparationSlot) ?? undefined);
const rejectedPreparation = shallowRef<Observation>();
let last: QuizStatus | undefined;
let timer: ReturnType<typeof setTimeout> | undefined;
let reading = false;
let sequence = 0;

const states = {
  incomplete: '课堂尚未完成，完成后可查看课后测验。',
  unavailable: '这门课暂未提供基础测验。',
  not_started: '这门课的基础测验尚未准备。',
  failed: '基础测验当前无法继续生成。课堂和讲义仍可打开。',
  unknown: pendingHint,
};
const stages = { topics: '正在整理知识点', questions: '正在准备试题', review: '正在检查试题' };
const action = computed(() => {
  const value = status.value;
  return (value?.state === 'not_started' || value?.state === 'failed') && value.retryable
    && !blockedDispatch.value && !rejectedPreparation.value ? value : undefined;
});
const preparationNotice = computed(() => blockedDispatch.value ? states.unknown
  : rejectedPreparation.value ? '当前无法准备基础测验。你可以重新读取进度，或返回课堂和讲义。'
    : '');
function sameObservation(current: QuizStatus, prior: Observation) {
  return 'version' in current && current.version === prior.version && current.generation === prior.generation;
}

function clearPendingPreparation() {
  writeStored(preparationSlot, null);
  blockedDispatch.value = undefined;
}

function accept(value: QuizStatus) {
  if (last && 'version' in last && 'version' in value && last.version === value.version) {
    const regression = value.generation < last.generation || (value.generation === last.generation && (
      (value.state === 'preparing' && last.state !== 'preparing')
      || (last.state === 'submitted' && value.state !== 'submitted')
    ));
    if (regression) {
      status.value = last;
      return;
    }
  }
  const offersPreparation = value.state === 'failed' || value.state === 'not_started';
  if (blockedDispatch.value && (!offersPreparation || !sameObservation(value, blockedDispatch.value))) {
    clearPendingPreparation();
  }
  if (rejectedPreparation.value && value.state !== 'unavailable'
    && (!offersPreparation || !sameObservation(value, rejectedPreparation.value))) {
    rejectedPreparation.value = undefined;
  }
  if (!offersPreparation) message.value = '';
  last = status.value = value;
}

function draftInvalid(reason: DraftAccessFailure) {
  handout = undefined;
  last = status.value = undefined;
  failure.value = reason === 'forbidden' ? 'forbidden' : 'error';
  message.value = reason === 'changed' ? '测验状态已变化，请重新读取。' : '';
}

function schedule() {
  clearTimeout(timer);
  if (!document.hidden && !controller.signal.aborted && status.value?.state === 'preparing') {
    timer = setTimeout(load, 2000);
  }
}

function handleFailure(error: unknown) {
  status.value = undefined;
  failure.value = (error instanceof FreeCourseError || error instanceof SessionError)
    && [401, 403, 404].includes(error.status) ? 'forbidden' : 'error';
  if (failure.value === 'forbidden') {
    last = undefined;
  }
}

function requestSignal() {
  return AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
}

async function load() {
  if (reading || preparing.value || controller.signal.aborted) return;
  const ticket = ++sequence;
  reading = true;
  failure.value = '';
  try {
    const result = submission.value
      ? await readQuizReview(props.course, submission.value, requestSignal())
      : await readBasicQuiz(props.course, requestSignal());
    if (controller.signal.aborted || ticket !== sequence) return;
    if (submission.value && (result.state !== 'submitted' || !result.items.some(item => item.question.id === question.value))) {
      throw new FreeCourseError(404, 'NOT_FOUND');
    }
    accept(result);
  } catch (error) {
    if (!controller.signal.aborted && ticket === sequence) handleFailure(error);
  } finally {
    if (ticket === sequence) {
      reading = false;
      schedule();
    }
  }
}

async function prepare() {
  const observed = action.value;
  if (!observed || preparing.value || reading || controller.signal.aborted) return;
  preparing.value = true;
  message.value = '';
  clearTimeout(timer);
  let verify = false;
  let sent: Observation | undefined;
  try {
    const identity = await readSession(requestSignal());
    if (controller.signal.aborted) return;
    if (identity.owner !== props.owner || identity.guest) throw new FreeCourseError(403, 'IDENTITY_CHANGED');
    const key = crypto.randomUUID();
    sent = { version: observed.version, generation: observed.generation };
    // A route change can abort the response after the server accepted the POST.
    // Keep the observed version and generation until a read resolves it.
    writeStored(preparationSlot, sent);
    const result = await prepareBasicQuiz(props.course, observed, identity.csrf, key, requestSignal());
    if (!controller.signal.aborted) {
      clearPendingPreparation();
      accept(result);
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    if ((error instanceof FreeCourseError || error instanceof SessionError) && [401, 403, 404].includes(error.status)) {
      if (sent) clearPendingPreparation();
      handleFailure(error);
      return;
    }
    if (!sent) {
      message.value = '暂时无法确认登录状态，请稍后再试。';
      return;
    }
    if (error instanceof FreeCourseError && (
      (error.status === 409
        && ['DEMO_CONTINUATION_ONLY', 'NOT_READY', 'STALE_VERSION', 'STALE_GENERATION', 'KEY_REUSED'].includes(error.code))
      || (error.status === 422 && error.code === 'INVALID_INPUT')
    )) {
      clearPendingPreparation();
      rejectedPreparation.value = sent;
    } else {
      blockedDispatch.value = sent;
    }
    verify = true;
  } finally {
    preparing.value = false;
    if (verify) await load();
    else schedule();
  }
}

watch([submission, question], () => {
  if (route?.params.view !== 'practice') return;
  handout = undefined;
  last = status.value = undefined;
  reading = false;
  void load();
});
onMounted(() => {
  document.addEventListener('visibilitychange', schedule);
  void load();
});
onUnmounted(() => {
  controller.abort();
  clearTimeout(timer);
  document.removeEventListener('visibilitychange', schedule);
});
</script>

<template>
  <section
    class="generated-practice"
    :class="{ surface: status?.state !== 'ready' && status?.state !== 'submitted' }"
    aria-label="课后练习"
  >
    <h1 v-if="status?.state !== 'ready' && status?.state !== 'submitted'">
      课后练习
    </h1>
    <WorkspaceState
      v-if="failure"
      :kind="failure"
      :detail="failure === 'forbidden' ? '当前身份无法查看这门课的基础测验。'
        : preparationNotice || message || '暂时无法读取基础测验。'"
      :retry="failure === 'error'"
      @retry="load"
    />
    <WorkspaceState
      v-else-if="!status"
      kind="loading"
      detail="正在读取基础测验。"
    />
    <p
      v-else-if="status.state === 'preparing'"
      role="status"
    >
      {{ stages[status.stage] }}。{{ status.auto_recovering ? automaticHint : '进度会自动更新。' }}
    </p>
    <BasicQuizPaper
      v-else-if="status.state === 'ready'"
      :key="status.version + ':' + status.paper"
      :quiz="status"
      :course="course"
      :owner="owner"
      @invalid="draftInvalid"
      @recap="accept"
    >
      <template #bookmark="{ source }">
        <MistakeBookmark
          :owner="owner"
          :source="source"
          @revoked="draftInvalid('forbidden')"
        />
      </template>
    </BasicQuizPaper>
    <QuizReview
      v-else-if="status.state === 'submitted'"
      :key="status.submission + ':' + question"
      :review="status"
      :course="course"
      :question="submission ? question : undefined"
      @open="openReview"
    >
      <template #bookmark="{ source }">
        <MistakeBookmark
          :owner="owner"
          :source="source"
          @revoked="draftInvalid('forbidden')"
        />
      </template>
    </QuizReview>
    <template v-else>
      <p role="status">
        {{ preparationNotice
          || (action?.state === 'failed' ? '测验生成中断，已保留进度，可以继续生成。' : states[status.state]) }}
      </p>
      <button
        v-if="action"
        type="button"
        class="primary"
        :disabled="preparing"
        @click="prepare"
      >
        {{ preparing ? '正在确认准备请求…' : action.state === 'failed' ? '继续生成' : '准备基础测验' }}
      </button>
      <button
        v-if="status.state === 'unknown' || blockedDispatch || rejectedPreparation"
        type="button"
        class="secondary"
        @click="load"
      >
        重新读取进度
      </button>
      <p
        v-if="message && !blockedDispatch"
        role="status"
      >
        {{ message }}
      </p>
    </template>
    <CourseMasterySummary
      v-if="!failure && status?.state === 'submitted'"
      :course="course"
      :owner="owner"
      :version="status.version"
      :revision="status.submission"
    />
  </section>
</template>

<style scoped>
.generated-practice { margin:12px auto 0; width:min(100%, 1240px); padding:clamp(16px, 3vw, 36px) clamp(16px, 3vw, 40px) 48px; }
.generated-practice.surface { width:min(calc(100% - 32px),1080px); }
</style>
