<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { cues, rounds, type BinaryLesson } from '../lessons/t131';
import { PauseGate, pausableDelay } from '../vendor/openmaic/pause-gate';
import BinaryFrame from './BinaryFrame.vue';
defineProps<{ lesson: BinaryLesson }>();
const index = ref(0);
const cue = computed(() => cues[index.value]!);
const round = computed(() => rounds[cue.value.round]);
const playing = ref(false);
const started = ref(false);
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
function onVisibility() { if (document.hidden) pause(); }
onMounted(() => document.addEventListener('visibilitychange', onVisibility));
onBeforeUnmount(() => { run?.abort(); document.removeEventListener('visibilitychange', onVisibility); });
const playLabel = computed(() => playing.value ? '暂停' : started.value ? '继续讲解' : '开始讲解');
</script>
<template>
  <section class="bs-lesson" aria-label="二分查找课堂">
    <div class="bs-layout">
      <nav class="bs-directory" aria-label="课堂场景">
        <strong>场景目录</strong>
        <button v-for="item in rounds" :key="item.id" type="button" :aria-current="round.id === item.id ? 'step' : undefined" @click="select(item.start)">{{ item.title }}</button>
      </nav>
      <article class="bs-panel">
        <h2>{{ round.title }}</h2>
        <BinaryFrame :frame="lesson.frames[index]!" :values="lesson.values" />
        <p class="bs-narration" :data-cue="cue.id"><b>启智导师</b>{{ cue.say }}</p>
        <div class="bs-controls" role="group" aria-label="课堂播放控制">
          <button type="button" title="上一步" aria-label="上一步" :disabled="index===round.start" @click="select(index-1)">‹</button>
          <button type="button" :title="playLabel" :aria-label="playLabel" :disabled="!cue.ms" @click="toggle">{{ playing ? 'Ⅱ' : '▶' }}</button>
          <button v-if="index < cues.length-1" type="button" :aria-label="index===round.end?'下一幕':'下一步'" :title="index===round.end?'下一幕':'下一步'" @click="select(index+1)">{{ index===round.end ? '下一幕 →' : '›' }}</button>
        </div>
      </article>
    </div>
  </section>
</template>
<style scoped>
.bs-lesson{--ink:#183751;--blue:#275db6;color:var(--ink)}
.bs-layout{display:grid;grid-template-columns:minmax(145px,200px) minmax(0,1fr);gap:18px;align-items:start}
.bs-directory,.bs-panel{background:#fff;border:1px solid #d6e0ea;border-radius:12px;padding:18px}
.bs-directory{display:grid;gap:6px}.bs-directory strong{font-size:.9rem;color:#536a80;margin-bottom:6px}
.bs-lesson button{font:inherit;cursor:pointer;color:var(--ink)}
.bs-directory button{border:0;border-radius:7px;background:transparent;text-align:left;padding:10px 8px}
.bs-directory button[aria-current]{background:#eaf1ff;color:var(--blue);font-weight:650}
.bs-panel h2{margin:0 0 16px}.bs-narration{line-height:1.65;margin:16px 0}.bs-narration b{color:var(--blue);display:block;font-size:.8rem}
.bs-controls{display:flex;align-items:center;justify-content:center;gap:10px}.bs-controls button{min-width:38px;min-height:38px;padding:5px 10px;background:white;border:1px solid #cad8e7;border-radius:8px}
.bs-controls button:nth-child(2){background:var(--blue);color:white}.bs-controls button:disabled{opacity:.45;cursor:default}
@media(max-width:850px){.bs-layout{grid-template-columns:1fr}.bs-directory{display:flex;flex-wrap:wrap;align-items:center}.bs-panel,.bs-directory{padding:12px}}
</style>
