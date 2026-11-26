<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { ClassroomLesson } from '../lessons/registry';
import StackPlates from './StackPlates.vue';
import StackFrame from './StackFrame.vue';
import { PauseGate, pausableDelay } from '../vendor/openmaic/pause-gate';
import LessonHandout from './LessonHandout.vue';
import BinaryFrame from './BinaryFrame.vue';
const props = defineProps<{ lesson: ClassroomLesson; initialIndex?: number; compactTitle?: string }>();
const emit = defineEmits<{ position:[index:number]; home:[] }>();
const index = ref(props.initialIndex ?? 0);
const animateStep = ref(false);
watch(index, (next, previous) => { animateStep.value = next === previous + 1; });
onMounted(() => emit('position',index.value));
watch(index, value => emit('position',value), {flush:'post'});
const cues = computed(() => props.lesson.plan.cues);
const rounds = computed(() => props.lesson.plan.rounds);
const cue = computed(() => cues.value[index.value]!);
const frameIndex = computed(() => props.lesson.frames.findIndex(frame => frame.frame_id === cue.value.frame));
const round = computed(() => rounds.value[cue.value.round]!);
const playing = ref(false);
const started = ref(false);
const directoryOpen = ref(true);
const gate = new PauseGate();
let run: AbortController | undefined;
function pause() {
  gate.set(true);
  playing.value = false;
}
function select(next: number) {
  pause();
  run?.abort();
  run = undefined;
  index.value = next;
}
async function toggle() {
  if (playing.value) { pause(); return; }
  if (!cue.value.ms) return;
  started.value = true;
  playing.value = true;
  gate.set(false);
  if (run) return;
  const controller = new AbortController();
  run = controller;
  while (cue.value.ms) {
    await pausableDelay(cue.value.ms,{gate,signal:controller.signal});
    if (controller.signal.aborted) return;
    index.value++;
  }
  playing.value = false;
  run = undefined;
}
const view = ref<'classroom'|'reading'|'practice'>('classroom');
const reviewQuestion = ref(false);
const practiceOpened = ref(false);
const selectedCase = ref<string|null>(null);
const codeButton = ref<HTMLButtonElement>();
const tabs = ref<HTMLElement>();
let readingScroll = 0;
async function switchView(next: typeof view.value, fromCode = false) {
  if (view.value === next) return;
  reviewQuestion.value = false;
  if (next === 'practice') practiceOpened.value = true;
  pause();
  if (view.value === 'reading') readingScroll = window.scrollY;
  animateStep.value = false;
  view.value = next;
  if (fromCode) selectedCase.value = round.value.id;
  await nextTick();
  if (fromCode) {
    const target = document.getElementById('case-'+round.value.id);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView?.({ block: 'start' });
  }
  else if (next === 'reading') window.scrollTo({top:readingScroll || tabs.value?.offsetTop || 0});
  else if (next === 'classroom') {
    (codeButton.value ?? tabs.value?.querySelector('button'))?.focus({ preventScroll: Boolean(props.compactTitle) });
    if (props.compactTitle) window.scrollTo({ top: 0 });
  }
}
async function review(id: string) {
  const target = props.lesson.plan.review[id];
  if (target === undefined) return;
  await switchView('reading');
  reviewQuestion.value = true;
  selectedCase.value = target;
  await nextTick();
  const anchor = document.getElementById(target === 'binary-missing' ? target : 'case-'+target);
  if (anchor instanceof HTMLDetailsElement) { anchor.open = true; anchor.querySelector('summary')?.focus(); }
  else anchor?.focus();
}
function onVisibility() { if (document.hidden) pause(); }
onMounted(() => document.addEventListener('visibilitychange', onVisibility));
onBeforeUnmount(() => { run?.abort(); document.removeEventListener('visibilitychange', onVisibility); });
const playLabel = computed(() => playing.value ? '暂停' : started.value ? '继续讲解' : '开始讲解');
</script>
<template>
  <section
    class="bs-lesson"
    :class="{ 'bs-compact': compactTitle }"
    :aria-label="lesson.plan.title+'课堂'"
  >
    <div
      class="bs-masthead"
      :class="{ 'bs-masthead--compact': compactTitle }"
    >
      <template v-if="compactTitle">
        <button
          class="bs-brand"
          type="button"
          aria-label="EduMind 返回首页"
          title="返回首页"
          @click="emit('home')"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="m12 2-10 5 10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5" /></svg>
          EduMind
          <small aria-hidden="true">返回首页</small>
        </button>
        <span class="bs-path">数据结构 <span>/</span> {{ lesson.plan.title }} v{{ lesson.plan.version }}</span>
      </template>
      <nav
        ref="tabs"
        class="bs-tabs"
        aria-label="课程视图"
      >
        <button
          type="button"
          :aria-pressed="view==='classroom'"
          @click="switchView('classroom')"
        >
          课堂
        </button>
        <button
          type="button"
          :aria-pressed="view==='reading'"
          @click="switchView('reading')"
        >
          讲解详解
        </button>
        <button
          type="button"
          :aria-pressed="view==='practice'"
          @click="switchView('practice')"
        >
          随堂练习
        </button>
      </nav>
    </div>
    <div class="bs-content">
      <header
        v-if="compactTitle"
        class="bs-view-title"
        :class="{ 'bs-reading-title': view === 'reading' }"
      >
        <div>
          <small>{{ view === 'reading' ? '讲解详解' : view === 'practice' ? '随堂练习' : '数据结构 / 线性结构' }}</small>
          <h1>{{ compactTitle }}</h1>
        </div>
        <button
          v-if="view === 'reading'"
          class="bs-back"
          type="button"
          @click="switchView(reviewQuestion ? 'practice' : 'classroom')"
        >
          <span aria-hidden="true">←</span> {{ reviewQuestion ? '返回随堂练习' : '返回课堂' }}
        </button>
      </header>
      <div
        v-if="view==='classroom'"
        class="bs-layout"
      >
        <nav
          class="bs-directory"
          :class="{collapsed:!directoryOpen}"
          aria-label="课堂场景"
        >
          <strong>场景目录</strong>
          <button
            class="bs-directory-toggle"
            type="button"
            :aria-expanded="directoryOpen"
            aria-controls="binary-rounds"
            @click="directoryOpen=!directoryOpen"
          >
            场景目录
          </button>
          <div id="binary-rounds">
            <button
              v-for="(item,i) in rounds"
              :key="item.id"
              type="button"
              :aria-current="round.id === item.id ? 'step' : undefined"
              @click="select(item.start)"
            >
              <span
                v-if="compactTitle"
                class="bs-round-number"
                aria-hidden="true"
              >{{ String(i+1).padStart(2,'0') }}</span>
              <span>{{ item.title }}</span>
            </button>
          </div>
          <div
            v-if="compactTitle"
            class="bs-goal"
          >
            <small>学习目标</small>
            <p>{{ lesson.plan.goal }}</p>
          </div>
        </nav>
        <article class="bs-panel">
          <header class="bs-stage-title">
            <span v-if="compactTitle">第 {{ cue.round+1 }} 幕</span>
            <h2>{{ round.title }}</h2>
          </header>
          <BinaryFrame
            v-if="lesson.kind==='binary'"
            :frame="lesson.frames[frameIndex]!"
            :values="lesson.values"
          />
          <StackPlates
            v-else-if="cue.plates"
            :cue="cue"
            :animate="animateStep"
            :stage="Boolean(compactTitle)"
          />
          <StackFrame
            v-else
            :frame="lesson.frames[frameIndex]!"
            :tag="cue.tag"
            :motion="animateStep ? cue.motion : undefined"
            :show-output="cue.showOutput"
          />
          <p
            class="bs-narration"
            :data-cue="cue.id"
          >
            <b><span
              v-if="compactTitle"
              class="bs-teacher-icon"
              aria-hidden="true"
            ><svg viewBox="0 0 24 24"><path d="m12 2-10 5 10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5" /></svg></span>启智导师</b><span aria-live="polite">{{ cue.say }}</span>
          </p>
          <div class="bs-player">
            <div
              class="bs-controls"
              role="group"
              aria-label="课堂播放控制"
            >
              <button
                class="bs-previous"
                type="button"
                title="上一步"
                aria-label="上一步"
                :disabled="index===round.start"
                @click="select(index-1)"
              >
                <svg
                  v-if="compactTitle"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path d="m15 6-6 6 6 6" /></svg>
                <template v-else>
                  ‹
                </template>
              </button>
              <button
                class="bs-toggle-play"
                type="button"
                :title="playLabel"
                :aria-label="playLabel"
                :disabled="!cue.ms"
                @click="toggle"
              >
                <svg
                  v-if="compactTitle"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path :d="playing ? 'M9 5v14m6-14v14' : 'm9 5 11 7-11 7z'" /></svg>
                <template v-else>
                  {{ playing ? 'Ⅱ' : '▶' }}
                </template>
              </button>
              <button
                v-if="index < cues.length-1"
                :class="{ 'bs-next-scene': index===round.end }"
                type="button"
                :aria-label="index===round.end?'下一幕':'下一步'"
                :title="index===round.end?'下一幕':'下一步'"
                @click="select(index+1)"
              >
                <svg
                  v-if="compactTitle && index!==round.end"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path d="m9 6 6 6-6 6" /></svg>
                <template v-else>
                  {{ index===round.end ? '下一幕 →' : '›' }}
                </template>
              </button>
              <button
                v-else
                class="bs-next-scene"
                type="button"
                title="进入随堂练习"
                @click="switchView('practice')"
              >
                进入随堂练习 →
              </button>
            </div>
            <button
              v-if="index===round.end && lesson.plan.cases.some(item => item.id === round.id)"
              ref="codeButton"
              type="button"
              :class="compactTitle ? 'bs-code-link' : 'secondary'"
              @click="switchView('reading',true)"
            >
              查看这一步的代码
            </button>
          </div>
        </article>
      </div>
      <section
        v-if="practiceOpened"
        v-show="view==='practice'"
      >
        <slot
          name="practice"
          :active="view==='practice'"
          :review="review"
        />
      </section>
      <LessonHandout
        v-show="view==='reading'"
        :lesson="lesson"
        :selected-case="selectedCase"
        :from-practice="reviewQuestion"
        :compact="Boolean(compactTitle)"
        @back="switchView(reviewQuestion ? 'practice' : 'classroom')"
      />
    </div>
  </section>
</template>
<style scoped>
.bs-lesson{--ink:#183751;--blue:#275db6;color:var(--ink)}
.bs-tabs{display:flex;gap:4px;margin-bottom:16px;border-bottom:1px solid #d6e0ea}.bs-tabs button{border:0;background:transparent;padding:10px 16px;border-bottom:3px solid transparent}.bs-tabs button[aria-pressed=true]{color:var(--blue);border-color:var(--blue);font-weight:bold}
.bs-layout{display:grid;grid-template-columns:minmax(145px,200px) minmax(0,1fr);gap:18px;align-items:start}
.bs-directory,.bs-panel{background:#fff;border:1px solid #d6e0ea;border-radius:12px;padding:18px}
.bs-directory{display:grid;gap:6px}.bs-directory #binary-rounds{display:grid;gap:6px}.bs-directory .bs-directory-toggle{display:none}.bs-directory strong{font-size:.9rem;color:#536a80;margin-bottom:6px}
.bs-lesson button{font:inherit;cursor:pointer;color:var(--ink)}
.bs-directory button{border:0;border-radius:7px;background:transparent;text-align:left;padding:10px 8px}
.bs-directory button[aria-current]{background:#eaf1ff;color:var(--blue);font-weight:650}
.bs-panel h2{margin:0 0 16px}.bs-narration{line-height:1.65;margin:16px 0}.bs-narration b{color:var(--blue);display:block;font-size:.8rem}
.bs-controls{display:flex;align-items:center;justify-content:center;gap:10px}.bs-controls button{min-width:38px;min-height:38px;padding:5px 10px;background:white;border:1px solid #cad8e7;border-radius:8px}
.bs-controls button:nth-child(2){background:var(--blue);color:white}.bs-controls button:disabled{opacity:.45;cursor:default}
@media(max-width:850px){.bs-directory strong{display:none}.bs-directory .bs-directory-toggle{display:inline-block}.bs-directory.collapsed #binary-rounds{display:none}.bs-directory #binary-rounds{display:flex;flex-wrap:wrap}.bs-layout{grid-template-columns:1fr}.bs-directory{display:flex;flex-wrap:wrap;align-items:center}.bs-panel,.bs-directory{padding:12px}}

.bs-compact {
  --ink:#222e46;
  --blue:var(--accent);
  --lesson-gutter:clamp(18px,4.5vw,65px);
}
.bs-masthead--compact {
  display:flex;
  align-items:center;
  gap:24px;
  min-height:67px;
  padding-inline:var(--lesson-gutter);
  background:var(--surface);
  border-bottom:1px solid var(--line);
}
.bs-masthead--compact .bs-tabs {
  align-self:stretch;
  margin:0 0 0 auto;
  gap:12px;
  border:0;
}
.bs-masthead--compact .bs-tabs button { padding:10px 18px; color:var(--muted); font-weight:600; }
.bs-masthead--compact .bs-tabs button[aria-pressed=true] { color:var(--accent); border-color:var(--focus); }
.bs-compact .bs-brand {
  display:inline-flex;
  align-items:center;
  gap:9px;
  padding:0;
  background:transparent;
  border:0;
  font:bold 23px Georgia,serif;
}
.bs-brand svg,.bs-teacher-icon svg,.bs-compact .bs-controls svg {
  fill:none;
  stroke:currentColor;
  stroke-width:1.7;
  stroke-linecap:round;
  stroke-linejoin:round;
}
.bs-brand svg { width:21px; height:21px; color:var(--accent); }
.bs-brand small { font:500 12px/1.6 -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif; color:var(--muted); }
.bs-brand:hover small { color:var(--accent); text-decoration:underline; }
.bs-path,.bs-view-title small { color:var(--muted); font-size:13px; }
.bs-path span { margin-inline:5px; color:#788498; }
.bs-compact .bs-content { max-width:1510px; margin:auto; padding:0 var(--lesson-gutter) 36px; }
.bs-view-title {
  display:flex;
  justify-content:space-between;
  align-items:center;
  gap:12px;
  padding:25px 0 20px;
}
.bs-compact .bs-view-title h1 { margin:3px 0 0; font-family:inherit; font-size:clamp(26px,3vw,38px); font-weight:760; line-height:1.2; letter-spacing:-.05em; }
.bs-reading-title { position:sticky; top:0; z-index:2; background:var(--canvas); }
.bs-back { border:1px solid var(--line); border-radius:8px; padding:8px 14px; background:var(--surface); white-space:nowrap; }
.bs-back:hover { border-color:var(--focus); color:var(--accent); }
.bs-compact .bs-directory,.bs-compact .bs-panel { border-color:var(--line); border-radius:14px; }
.bs-compact .bs-directory { padding:14px 9px; gap:0; }
.bs-compact .bs-directory strong { padding:4px 10px 11px; margin:0; color:var(--muted); font-size:13px; font-weight:620; }
.bs-compact .bs-directory #binary-rounds { gap:5px; }
.bs-compact .bs-directory #binary-rounds button {
  display:flex;
  align-items:baseline;
  gap:7px;
  padding:9px;
  border:1px solid transparent;
  font-size:14px;
  line-height:1.45;
}
.bs-compact .bs-directory #binary-rounds button:hover { background:var(--canvas); }
.bs-compact .bs-directory #binary-rounds button[aria-current] { background:var(--accent-soft); border-color:#e0e6ff; font-weight:650; }
.bs-round-number { color:var(--muted); font:12px 'SFMono-Regular',Consolas,monospace; }
.bs-goal { margin:17px 9px 1px; padding:13px 0 2px; border-top:1px solid var(--line); color:var(--muted); font-size:13px; }
.bs-goal small { font-size:13px; }
.bs-goal p { margin:3px 0 0; }
.bs-compact .bs-panel { padding:0 14px; min-width:0; }
.bs-compact .bs-stage-title { padding:15px 6px 13px; }
.bs-stage-title span { display:block; margin-bottom:2px; color:var(--accent); font-size:12px; font-weight:650; }
.bs-compact .bs-stage-title h2 { margin:0; font-size:clamp(19px,2vw,25px); font-weight:720; line-height:1.2; letter-spacing:-.025em; }
.bs-compact .bs-panel :deep(figure) {
  position:relative;
  display:grid;
  place-items:center;
  min-height:318px;
  padding:0;
  background:radial-gradient(#c6d1e3 1px,transparent 1px) 2px 2px / 16px 16px, #eef2f8;
  border:0;
  border-radius:10px;
}
.bs-compact .bs-panel :deep(figure > svg) { width:100%; max-width:none; max-height:295px; }
.bs-compact .bs-panel :deep(figcaption) {
  position:absolute;
  z-index:1;
  top:12px;
  left:12px;
  align-items:center;
  gap:8px;
  color:var(--muted);
  font-size:12px;
}
.bs-compact .bs-panel :deep(figcaption b),.bs-compact .bs-panel :deep(.plates figcaption) {
  padding:3px 7px;
  border-radius:5px;
  background:var(--surface);
  color:var(--accent);
}
.bs-compact .bs-narration { display:flex; align-items:baseline; gap:10px; min-height:53px; padding:11px 6px; margin:0; line-height:1.55; }
.bs-compact .bs-narration b { flex:none; display:inline-flex; align-items:center; gap:6px; font-size:13px; }
.bs-teacher-icon { display:grid; place-items:center; width:25px; height:25px; border-radius:7px; background:var(--accent-soft); }
.bs-teacher-icon svg { width:14px; height:14px; }
.bs-compact .bs-player {
  display:grid;
  grid-template-columns:1fr auto 1fr;
  grid-template-areas:". controls code";
  align-items:center;
  gap:6px;
  padding:10px 6px 12px;
  border-top:1px solid var(--line);
}
.bs-compact .bs-controls { grid-area:controls; display:grid; grid-template-columns:108px 34px 108px; justify-items:start; gap:5px; }
.bs-compact .bs-controls button { display:grid; place-items:center; min-width:34px; min-height:34px; height:34px; padding:0; border:0; background:transparent; color:var(--muted); }
.bs-compact .bs-controls svg { width:17px; height:17px; }
.bs-compact .bs-controls .bs-previous { justify-self:end; }
.bs-compact .bs-controls .bs-toggle-play,.bs-compact .bs-controls .bs-next-scene { background:var(--accent-soft); color:var(--accent); }
.bs-compact .bs-controls .bs-next-scene { padding-inline:7px; font-size:12px; font-weight:650; white-space:nowrap; }
.bs-compact .bs-controls button:hover:not(:disabled) { background:#e2e7ff; color:var(--accent); }
.bs-compact .bs-code-link { grid-area:code; justify-self:end; padding:6px 0; border:0; background:transparent; color:var(--accent); font-size:13px; }
.bs-code-link:hover { text-decoration:underline; }
@media(min-width:851px) { .bs-compact .bs-layout { grid-template-columns:214px minmax(0,1fr); gap:16px; } }
@media(max-width:850px) {
  .bs-masthead--compact { flex-wrap:wrap; gap:4px 14px; padding-top:10px; }
  .bs-masthead--compact .bs-tabs { width:100%; margin-left:0; }
  .bs-compact .bs-goal { width:100%; }
  .bs-compact .bs-panel :deep(figure) { min-height:178px; }
}
@media(max-width:620px) {
  .bs-compact .bs-narration { flex-direction:column; gap:3px; }
  .bs-compact .bs-player { grid-template-columns:1fr; grid-template-areas:"controls" "code"; }
  .bs-compact .bs-code-link { justify-self:center; }
}
</style>
