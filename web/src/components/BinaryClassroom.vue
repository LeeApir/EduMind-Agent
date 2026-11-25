<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { cues, rounds, type BinaryLesson } from '../lessons/t131';
import { PauseGate, pausableDelay } from '../vendor/openmaic/pause-gate';
import BinaryHandout from './BinaryHandout.vue';
import BinaryFrame from './BinaryFrame.vue';
const props = defineProps<{ lesson: BinaryLesson; initialIndex?: number }>();
const emit = defineEmits<{ position:[index:number] }>();
const index = ref(props.initialIndex ?? 0);
onMounted(() => emit('position',index.value));
watch(index, value => emit('position',value), {flush:'post'});
const cue = computed(() => cues[index.value]!);
const round = computed(() => rounds[cue.value.round]);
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
const selectedCase = ref<number|null>(null);
const codeButton = ref<HTMLButtonElement>();
const tabs = ref<HTMLElement>();
let readingScroll = 0;
async function switchView(next: typeof view.value, fromCode = false) {
  if (view.value === next) return;
  reviewQuestion.value = false;
  if (next === 'practice') practiceOpened.value = true;
  pause();
  if (view.value === 'reading') readingScroll = window.scrollY;
  view.value = next;
  if (fromCode) selectedCase.value = cue.value.round;
  await nextTick();
  if (fromCode) document.getElementById('case-'+round.value.id)?.focus();
  else if (next === 'reading') window.scrollTo({top:readingScroll || tabs.value?.offsetTop || 0});
  else if (next === 'classroom') (codeButton.value ?? tabs.value?.querySelector('button'))?.focus();
}
async function review(id: string) {
  const target = ({increase_left:1, decrease_right:0, found_index:2, missing_result:-1} as Record<string,number>)[id];
  if (target === undefined) return;
  await switchView('reading');
  reviewQuestion.value = true;
  selectedCase.value = target;
  await nextTick();
  const anchor = document.getElementById(target < 0 ? 'binary-missing' : 'case-'+rounds[target]!.id);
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
    aria-label="二分查找课堂"
  >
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
            v-for="item in rounds"
            :key="item.id"
            type="button"
            :aria-current="round.id === item.id ? 'step' : undefined"
            @click="select(item.start)"
          >
            {{ item.title }}
          </button>
        </div>
      </nav>
      <article class="bs-panel">
        <h2>{{ round.title }}</h2>
        <BinaryFrame
          :frame="lesson.frames[index]!"
          :values="lesson.values"
        />
        <p
          class="bs-narration"
          :data-cue="cue.id"
        >
          <b>启智导师</b>{{ cue.say }}
        </p>
        <div
          class="bs-controls"
          role="group"
          aria-label="课堂播放控制"
        >
          <button
            type="button"
            title="上一步"
            aria-label="上一步"
            :disabled="index===round.start"
            @click="select(index-1)"
          >
            ‹
          </button>
          <button
            type="button"
            :title="playLabel"
            :aria-label="playLabel"
            :disabled="!cue.ms"
            @click="toggle"
          >
            {{ playing ? 'Ⅱ' : '▶' }}
          </button>
          <button
            v-if="index < cues.length-1"
            type="button"
            :aria-label="index===round.end?'下一幕':'下一步'"
            :title="index===round.end?'下一幕':'下一步'"
            @click="select(index+1)"
          >
            {{ index===round.end ? '下一幕 →' : '›' }}
          </button>
          <button
            v-else
            type="button"
            title="进入随堂练习"
            @click="switchView('practice')"
          >
            进入随堂练习 →
          </button>
        </div>
        <button
          v-if="index===round.end"
          ref="codeButton"
          type="button"
          class="secondary"
          @click="switchView('reading',true)"
        >
          查看这一步的代码
        </button>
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
    <BinaryHandout
      v-show="view==='reading'"
      :lesson="lesson"
      :selected-case="selectedCase"
      :from-practice="reviewQuestion"
      @back="switchView(reviewQuestion ? 'practice' : 'classroom')"
    />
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
</style>
