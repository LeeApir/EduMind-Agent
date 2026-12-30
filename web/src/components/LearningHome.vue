<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { routeLocationKey, routerKey } from 'vue-router';
import { readExtensionChoice, type ExtensionChoice } from '../api/courseRecommendations';
import {
  extensionDraft, forgetExtension, openExtensionCourse, returnFromExtension,
} from '../lessons/courseExtensionNavigation';
import { ensureCatalogSession } from '../api/catalog';
import { FreeCourseError, readStored, writeStored } from '../api/freeCourses';
import { submitCourseGenerationJob } from '../api/courseGenerationJobs';
import type { PersonalCourse, SharedCourse } from '../api/courseLibrary';
import CourseExtensionDialog from './CourseExtensionDialog.vue';
import EduMindMark from './EduMindMark.vue';
import CourseLibrary from './CourseLibrary.vue';
const props = withDefaults(defineProps<{ mode: 'catalog_only' | 'dynamic'; active?: boolean; suggestedGoal?:string; courseGenerationAvailable?: boolean; allowPrivate?: boolean; initialGoal?: string; homeView?: 'recent' | 'shared' | null }>(), {active:true,suggestedGoal:'',courseGenerationAvailable:false,allowPrivate:true,initialGoal:''});
const emit = defineEmits<{
  personal: [course: PersonalCourse];
  shared: [course: SharedCourse];
  practice: [course: PersonalCourse];
  clearSuggestion: [];
  generationJob: [courseId: string];
  requestAccount: [goal: string];
  requestLibraryLogin: [];
}>();
const goal = ref(''); const owner = ref('');
const route = inject(routeLocationKey, undefined);
const router = inject(routerKey, undefined);
const invalidatedToken = ref<string>();
const proposal = computed(() => router && route?.query.extension !== invalidatedToken.value && props.active && props.allowPrivate && owner.value
  ? extensionDraft(router, route?.query.extension, owner.value) : undefined);
const expiredProposal = computed(() => props.active && route?.query.extension !== undefined
  && !proposal.value && Boolean(owner.value));
const extensionInput = ref<string>();
const availableExtension = shallowRef<ExtensionChoice>();
let checkingExtension: AbortController | undefined;
watch(proposal, (current, previous) => {
  checkingExtension?.abort();
  extensionInput.value = undefined;
  availableExtension.value = undefined;
  error.value = '';
  if (router && previous && previous.token !== current?.token) forgetExtension(router, previous.token);
}, { flush: 'sync' });
const goalInput = computed({
  get: () => proposal.value ? extensionInput.value ?? proposal.value.goal : goal.value,
  set: (value: string) => { if (proposal.value) extensionInput.value = value; else goal.value = value; },
});

const loading = ref(true); const busy = ref(false); const error = ref('');
const generationEnabled = computed(() => props.mode === 'dynamic' && props.courseGenerationAvailable);
const goalSlot = ref<HTMLElement>();
const goalForm = ref<HTMLFormElement>();
const goalField = ref<HTMLTextAreaElement>();
const goalExamples = ref<HTMLDialogElement>();
const docked = ref(false);
const inlineHeight = ref(0);
const dockHeight = ref(0);
const keyboardInset = ref(0);
const examples = [
  '用一个具体例子讲清银行家算法的安全性检查',
  '用图示演示怎样在单链表头部插入节点',
  '从零开始理解进程和线程，有什么区别？',
];
let composing = false;
let frame: number | undefined;
let composerObserver: ResizeObserver | undefined;
let acceptedGoal: { goal: string; course: string } | undefined;

function updateComposer() {
  frame = undefined;
  const slot = goalSlot.value;
  const form = goalForm.value;
  if (!props.active || !slot || !form || slot.offsetHeight === 0) {
    docked.value = false;
    keyboardInset.value = 0;
    return;
  }
  const top = window.innerWidth <= 850 ? 56 : 24;
  const next = slot.getBoundingClientRect().bottom <= top;
  // Keep the inline space occupied when the same form moves into the fixed bar.
  if (next && !docked.value) inlineHeight.value = slot.offsetHeight;
  docked.value = next;
  if (!next) return;

  dockHeight.value = form.offsetHeight;
  const viewport = window.visualViewport;
  keyboardInset.value = viewport && form.contains(document.activeElement)
    ? Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop) : 0;
}

function scheduleComposer() {
  if (frame === undefined) frame = window.requestAnimationFrame(updateComposer);
}

watch([goalSlot, goalForm], ([slot, form]) => {
  composerObserver?.disconnect();
  if (slot) composerObserver?.observe(slot);
  if (form) composerObserver?.observe(form);
  scheduleComposer();
}, { flush: 'post' });

function handleGoalKey(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229 || composing) return;
  event.preventDefault();
  if (!loading.value && !busy.value) goalForm.value?.requestSubmit();
}

async function applyExample(example: string) {
  goalInput.value = example;
  goalExamples.value?.close?.();
  await nextTick();
  goalField.value?.focus({ preventScroll: true });
}

const pendingOm = new Map<string, string>();
let epoch = 0;
let controller = new AbortController();
watch(goal, () => {
  if (owner.value) writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value });
});

async function initialize() {
  controller.abort();
  controller = new AbortController();
  const token = ++epoch;
  loading.value = true;
  try {
    const session = await ensureCatalogSession();
    if (token !== epoch || owner.value === session.owner) return;
    const saved = readStored<{ goal: string }>(`edumind:free:goal:${session.owner}`);
    owner.value = session.owner;
    goal.value = props.initialGoal || (typeof saved?.goal === 'string' ? saved.goal : '');
  } catch {
    if (token === epoch) error.value = '无法读取当前学习身份，请重试。';
  } finally {
    if (token === epoch) loading.value = false;
  }
}
function cancelExtension() {
  if (router && proposal.value && !busy.value) returnFromExtension(router, proposal.value);
}

async function chooseExistingExtension(choice: ExtensionChoice, signal: AbortSignal) {
  if (!router || !proposal.value || (choice.kind !== 'open_existing' && choice.kind !== 'resume_existing')) return;
  await openExtensionCourse(router, choice, signal);
}

async function validateExtensionGoal(draft: NonNullable<typeof proposal.value>): Promise<boolean> {
  const request = checkingExtension = new AbortController();
  const signal = AbortSignal.any([controller.signal, request.signal, AbortSignal.timeout(15000)]);
  try {
    const fresh = await readExtensionChoice(draft.scope, signal);
    signal.throwIfAborted();
    if (!props.active || proposal.value !== draft || goalInput.value.trim() !== draft.goal) return false;
    if (fresh.kind === 'open_existing' || fresh.kind === 'resume_existing') {
      availableExtension.value = fresh;
    } else if (fresh.kind === 'propose_generation' && fresh.goal === draft.goal) {
      return generationEnabled.value;
    } else {
      error.value = '拓展课程选项已更新，请返回课程分析重新确认。';
    }
  } catch (failure) {
    if (controller.signal.aborted || request.signal.aborted) return false;
    if (failure instanceof FreeCourseError && [401, 403, 404, 409].includes(failure.status)) {
      if (router) forgetExtension(router, draft.token);
      extensionInput.value = undefined;
      invalidatedToken.value = draft.token;
    } else {
      error.value = '无法核对拓展课程，请重试。';
    }
  } finally {
    if (checkingExtension === request) checkingExtension = undefined;
  }
  return false;
}

async function start(): Promise<void> {
  const target = goalInput.value.trim();
  const extension = proposal.value;
  if (!props.active || busy.value || loading.value || composing || expiredProposal.value || !target || target.length > 4000) return;
  if (!props.allowPrivate) { emit('requestAccount', goal.value); return; }
  if (!generationEnabled.value) {
    if (extension) { error.value = '当前未开放课程生成。'; return; }
    const saved = writeStored(`edumind:free:goal:${owner.value}`, { goal: goal.value });
    error.value = saved ? '目标已保存在此标签页。' : '未能保存，刷新前请复制目标。';
    return;
  }
  // A receipt may arrive before the router finishes checking the next page.
  if (acceptedGoal?.goal === target) {
    emit('generationJob', acceptedGoal.course);
    return;
  }
  busy.value = true; error.value = ''; const token = epoch;
  try {
    const session = await ensureCatalogSession(); if (token !== epoch) return;
    if (session.owner !== owner.value) {
      error.value = '学习身份已变化，请重新读取后提交。';
      owner.value = '';
      return;
    }
    if (extension && target === extension.goal && !await validateExtensionGoal(extension)) return;
    if (!props.active || !generationEnabled.value || (extension && proposal.value !== extension)) return;
    const slot = `edumind:om:submit:${session.owner}:${target}`;
    const saved = pendingOm.get(slot) ?? readStored<string>(slot);
    const requestKey = typeof saved === 'string' && saved ? saved : crypto.randomUUID();
    pendingOm.set(slot, requestKey);
    writeStored(slot, requestKey);
    const job = await submitCourseGenerationJob(target, session.csrf, requestKey);
    pendingOm.delete(slot);
    try { sessionStorage.removeItem(slot); } catch { /* The acknowledged request is already durable. */ }
    if (token === epoch && props.active) {
      if (extension && router) forgetExtension(router, extension.token);
      acceptedGoal = { goal: target, course: job.course_id };
      emit('generationJob', job.course_id);
    }
  } catch (failure) {
    if (token === epoch) {
      const code = failure instanceof FreeCourseError ? failure.code : undefined;
      error.value = code === 'PROVIDER_CAPABILITY_UNAVAILABLE'
        ? '当前没有可用的课堂模型配置，目标已保留。'
        : code === 'OM_GENERATION_DISABLED'
          ? '当前未开放课程生成，目标已保留。'
          : '暂时无法确认提交。可以保留目标，重试同一请求。';
    }
  }
  finally { if (token === epoch) busy.value = false; }
}
watch(() => props.active, value => {
  if (value) void initialize();
  else {
    epoch += 1;
    controller.abort();
    loading.value = false;
    busy.value = false;
    acceptedGoal = undefined;
    composing = false;
    goalExamples.value?.close?.();
  }
  scheduleComposer();
});
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    composerObserver = new ResizeObserver(scheduleComposer);
    if (goalSlot.value) composerObserver.observe(goalSlot.value);
    if (goalForm.value) composerObserver.observe(goalForm.value);
  }
  window.addEventListener('scroll', scheduleComposer, { passive: true });
  window.addEventListener('resize', scheduleComposer);
  window.visualViewport?.addEventListener('resize', scheduleComposer);
  window.visualViewport?.addEventListener('scroll', scheduleComposer);
  scheduleComposer();
  if (props.active) void initialize();
});
onBeforeUnmount(() => {
  checkingExtension?.abort();
  epoch += 1;
  controller.abort();
  composerObserver?.disconnect();
  window.removeEventListener('scroll', scheduleComposer);
  window.removeEventListener('resize', scheduleComposer);
  window.visualViewport?.removeEventListener('resize', scheduleComposer);
  window.visualViewport?.removeEventListener('scroll', scheduleComposer);
  if (frame !== undefined) window.cancelAnimationFrame(frame);
});
</script>
<template>
  <main
    class="learning-home"
    :class="{ 'learning-home--docked': docked }"
    :style="{ '--goal-inline-height': inlineHeight + 'px', '--goal-dock-height': dockHeight + 'px', '--goal-keyboard-inset': keyboardInset + 'px' }"
  >
    <section
      class="goal-studio"
      aria-labelledby="goal-title"
    >
      <header class="goal-brand">
        <div
          class="goal-wordmark"
          aria-label="EduMind"
          role="img"
        >
          <EduMindMark />
          <span>Edu<b>Mind</b></span>
        </div>
        <h1 id="goal-title">
          今天想学点什么？
        </h1>
      </header>
      <div
        v-if="expiredProposal"
        class="goal-suggestion"
        role="status"
      >
        <p>拓展目标已失效，请返回课程分析重新选择。</p>
        <button
          type="button"
          class="secondary"
          @click="router?.replace({ name: 'learning' })"
        >
          使用普通首页
        </button>
      </div>
      <div
        v-else-if="suggestedGoal && !proposal"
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
      <div
        v-if="proposal"
        class="goal-suggestion"
        aria-label="拓展学习目标"
        role="region"
      >
        <h2>拓展学习目标</h2>
        <p>确认下方目标后，点击「进入课堂」。</p>
        <button
          class="secondary"
          type="button"
          :disabled="busy"
          @click="cancelExtension"
        >
          取消并返回课程分析
        </button>
      </div>
      <div
        v-if="!expiredProposal"
        ref="goalSlot"
        class="goal-slot"
      >
        <form
          ref="goalForm"
          class="goal-composer"
          @submit.prevent="start"
          @focusin="scheduleComposer"
          @focusout="scheduleComposer"
        >
          <label
            class="visually-hidden"
            for="learning-goal"
          >这次学习的目标</label>
          <div class="goal-controls">
            <textarea
              id="learning-goal"
              ref="goalField"
              v-model="goalInput"
              rows="3"
              maxlength="4000"
              :readonly="busy"
              :placeholder="docked ? '想学点什么？输入目标，新建一门课…' : '输入学习目标，比如「用生活中的例子讲清楚银行家算法」'"
              @compositionstart="composing = true"
              @compositionend="composing = false"
              @keydown="handleGoalKey"
            />
            <div class="goal-footer">
              <button
                class="goal-example"
                type="button"
                aria-label="试试示例"
                title="试试示例"
                :disabled="busy"
                @click="goalExamples?.showModal?.()"
              >
                <svg
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path d="M9 18c0-4-4-4-4-9a7 7 0 1 1 14 0c0 5-4 5-4 9zm1 3h4" /></svg>
                <span>试试示例</span>
              </button>
              <button
                class="primary goal-submit"
                type="submit"
                :disabled="busy || loading || !goalInput.trim()"
              >
                {{ busy ? '正在确认请求…' : generationEnabled || !allowPrivate ? '进入课堂' : '保存学习目标' }}
                <svg
                  v-if="!busy && (generationEnabled || !allowPrivate)"
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.7"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path d="M12 20V4m-7 7 7-7 7 7" />
                </svg>
              </button>
            </div>
          </div>
          <p
            v-if="!generationEnabled && allowPrivate"
            class="goal-mode"
          >
            课程生成当前不可用。可在设置中核对模型、授权和费用状态，已有课程可继续学习。
          </p>
          <p
            v-if="error"
            class="home-error"
            :role="generationEnabled ? 'alert' : 'status'"
          >
            {{ error }}
          </p>
        </form>
      </div>
      <dialog
        ref="goalExamples"
        class="goal-examples"
        aria-labelledby="goal-examples-title"
      >
        <header>
          <h2 id="goal-examples-title">
            试试这些学习目标
          </h2>
          <button
            class="secondary"
            type="button"
            @click="goalExamples?.close?.()"
          >
            关闭
          </button>
        </header>
        <button
          v-for="example in examples"
          :key="example"
          class="secondary goal-example-choice"
          type="button"
          @click="applyExample(example)"
        >
          {{ example }}
        </button>
      </dialog>
      <CourseExtensionDialog
        v-if="availableExtension && proposal"
        :scope="proposal.scope"
        :title="availableExtension.title"
        :initial="availableExtension"
        :proceed="chooseExistingExtension"
        @close="availableExtension = undefined"
        @invalidated="availableExtension = undefined"
      />
    </section>

    <CourseLibrary
      v-if="owner"
      :key="owner"
      :owner="owner"
      :active="active"
      :signed-in="allowPrivate"
      :shared-entry="route?.query.library === 'shared' || (!route?.query.library && homeView === 'shared')"
      @practice="emit('practice', $event)"
      @login="emit('requestLibraryLogin')"
      @personal="emit('personal', $event)"
      @shared="emit('shared', $event)"
    />
  </main>
</template>

<style scoped>
.learning-home {
  --goal-side-inset:var(--sidebar-width);
  --goal-gutter:clamp(35px, 5vw, 92px);
  --accent:#3658db; --ink:#192641; --muted:#69788e; --line:#e3e8f1;
  color:var(--ink); font:15px/1.55 "PingFang SC","Microsoft YaHei",system-ui,sans-serif;
  --goal-bottom-gap:max(24px, env(safe-area-inset-bottom));
  --goal-bottom-inset:calc(var(--goal-bottom-gap) + var(--goal-keyboard-inset));
  max-width:1510px;
  margin:auto;
  padding:0 var(--goal-gutter) 150px;
}
.learning-home:has(.tools.inside) .goal-studio { display:none; }
.learning-home:has(.tools.inside) > .goal-studio + section { margin-top:0; padding-top:90px; }
.learning-home > section + section { margin-top:20px; }
.learning-home > .goal-studio + section { margin-top:clamp(40px, 6.4vh, 76px); }
.learning-home h2,.learning-home h3,.learning-home p { margin:0; }
.goal-studio { max-width:790px; margin-inline:auto; padding-top:clamp(60px, 9vh, 110px); }
.goal-brand { text-align:center; margin-bottom:29px; }
.goal-wordmark { display:flex; justify-content:center; align-items:center; gap:14px; font:700 52px/1.14 system-ui; letter-spacing:-2px; }
.goal-wordmark svg { width:clamp(44px,6vw,64px); height:auto; flex:none; }
.goal-wordmark b { letter-spacing:-2px; color:var(--accent); font-weight:inherit; }
.learning-home h1 { margin:11px 0 0; font-family:inherit; line-height:1.55; font-size:17px; font-weight:400; letter-spacing:1px; color:#65748d; }
.goal-composer { padding:22px 20px 16px; border:1px solid #dbe3f0; border-radius:24px; background:#ffffffee; box-shadow:0 14px 42px -17px #2d4b8f2b,0 2px 4px #4f699509; }
.goal-composer:focus-within { border-color:var(--accent); }
.goal-composer textarea { display:block; width:100%; height:112px; line-height:1.7; padding:0 4px; resize:none; border:0; border-radius:8px; background:transparent; color:var(--ink); font-size:17px; }
.goal-composer textarea::placeholder { color:#8994a8; }
.goal-footer { display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px 14px; }
.goal-footer { align-items:center; flex:none; margin-top:0; }
.goal-footer .primary.goal-submit { height:42px; min-height:0; padding:0 17px; border:0; gap:8px; font-size:15px; font-weight:550; box-shadow:0 3px 6px #183b9f12; margin-inline-start:auto; border-radius:13px; white-space:nowrap; }
.goal-example { display:inline-flex; align-items:center; justify-content:center; gap:5px; padding:6px 10px; border:0; border-radius:18px; font-size:14px; color:var(--muted); background:#f5f7fb; }
.goal-footer .goal-submit:disabled:has(svg) { opacity:1; }
.goal-composer textarea:focus-visible { outline:none; }
.goal-composer:focus-within { box-shadow:0 0 0 3px #477bfc18; }
.goal-example:hover { color:var(--accent); background:var(--accent-soft); }
.goal-example svg { width:17px; height:17px; fill:none; stroke:currentColor; stroke-width:1.7; stroke-linecap:round; stroke-linejoin:round; }
.learning-home .goal-mode,.learning-home .home-error { margin-top:8px; font-size:13px; }
.goal-mode { color:var(--muted); }
.home-error { color:#a12830; overflow-wrap:anywhere; }
.goal-suggestion { margin-bottom:14px; padding:12px; background:var(--accent-soft); border-radius:8px; }
.goal-examples { width:min(440px, calc(100% - 32px)); max-height:85dvh; padding:20px; border:1px solid var(--line); border-radius:18px; background:var(--surface); color:var(--ink); }
.goal-examples::backdrop { background:#19264155; }
.goal-examples header { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:12px; }
.goal-examples .goal-example-choice { display:block; width:100%; margin-top:8px; text-align:start; }
.learning-home--docked { padding-bottom:calc(var(--goal-dock-height, 100px) + var(--goal-bottom-inset) + 36px); }
.learning-home--docked :deep(.library :is(button, a, input)) { scroll-margin-bottom:calc(var(--goal-dock-height, 100px) + var(--goal-bottom-inset) + 12px); }
.learning-home--docked .goal-slot { height:var(--goal-inline-height); }
.learning-home--docked::after { content:""; position:fixed; inset:auto 0 0 var(--goal-side-inset); height:145px; pointer-events:none; background:linear-gradient(transparent,#fafbfdee 92%); }
.learning-home--docked .goal-composer {
  position:fixed;
  z-index:4;
  inset-inline:var(--goal-side-inset) 0;
  bottom:var(--goal-bottom-inset);
  width:min(790px, calc(100% - var(--goal-side-inset) - 2 * var(--goal-gutter)));
  margin-inline:auto;
  padding:12px 13px 12px 23px; border-radius:22px; background:white;
  box-shadow:0 12px 35px #203e8b2a;
}
.learning-home--docked .goal-controls { display:flex; align-items:center; gap:12px; }
.learning-home--docked textarea { min-width:0; flex:1; height:28px; font-size:16px; }
.learning-home--docked textarea:focus { height:82px; }
.learning-home--docked .goal-footer { align-self:flex-end; margin:0; }
.learning-home--docked .goal-example span { display:none; }
.learning-home--docked .goal-example { width:42px; }
.learning-home--docked .goal-footer .goal-submit { padding-inline:12px; }
.visually-hidden { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip-path:inset(50%); white-space:nowrap; border:0; }

@media (max-width:850px) {
  .learning-home { --goal-side-inset:0px; }
}
@media (max-width:760px) {
  .learning-home { --goal-gutter:17px; --goal-bottom-gap:max(14px, env(safe-area-inset-bottom)); }
  .learning-home > .goal-studio + section { margin-top:32px; }
  .learning-home:has(.tools.inside) > .goal-studio + section { padding-top:70px; }
  .goal-studio { padding-top:85px; }
  .goal-wordmark { font-size:36px; }
  .goal-wordmark svg { width:46px; }
  .learning-home h1 { font-size:15px; }
  .goal-footer .primary.goal-submit { height:37px; font-size:14px; padding-inline:12px; gap:4px; }
  .goal-example { font-size:12px; padding:6px; }
  .learning-home--docked .goal-controls { gap:5px; }
  .learning-home--docked .goal-footer .primary.goal-submit:has(svg) { width:37px; padding:0; font-size:0; gap:0; }
  .goal-brand { margin-bottom:20px; }
  .goal-composer { padding:14px 12px 12px; border-radius:18px; }
  .goal-composer textarea { height:100px; font-size:15px; }
  .learning-home--docked .goal-composer { width:calc(100% - 26px); padding:9px; border-radius:17px; }
  .learning-home--docked .goal-footer { gap:4px; }
  .learning-home--docked .goal-footer .goal-submit { padding-inline:8px; }
}
</style>
