<script setup lang="ts">
import { computed, inject, nextTick, shallowRef, watch } from 'vue';
import { routerKey } from 'vue-router';
import type { ExtensionCard, ExtensionChoice } from '../api/courseRecommendations';
import {
  openExtensionCourse, rememberExtensionReturn, stageExtension, takeExtensionReturn,
} from '../lessons/courseExtensionNavigation';
import CourseExtensionDialog from './CourseExtensionDialog.vue';

const props = defineProps<{ owner: string; course: string; version: string; cards: ExtensionCard[] }>();
const emit = defineEmits<{ invalidated: [] }>();
const router = inject(routerKey, undefined);
const selection = shallowRef<ExtensionCard>();
const buttons = new Map<string, HTMLButtonElement>();
let launcher: HTMLElement | undefined;
let scroll = 0;
const scope = computed(() => selection.value
  ? { course: props.course, version: props.version, key: selection.value.extension_key } : undefined);

function open(card: ExtensionCard, event: MouseEvent) {
  if (!router || selection.value) return;
  launcher = event.currentTarget as HTMLElement;
  scroll = window.scrollY;
  selection.value = card;
}

async function close() {
  selection.value = undefined;
  await nextTick();
  window.scrollTo({ top: scroll });
  launcher?.focus({ preventScroll: true });
  launcher = undefined;
}

async function proceed(choice: ExtensionChoice, signal: AbortSignal) {
  if (!router || !scope.value) return;
  signal.throwIfAborted();
  const origin = { scope: scope.value, owner: props.owner, scroll };
  if (choice.kind === 'propose_generation') {
    await stageExtension(router, origin, choice.goal);
  } else if (choice.kind !== 'unavailable') {
    rememberExtensionReturn(router, origin);
    await openExtensionCourse(router, choice, signal);
  }
}

watch(() => [props.owner, props.course, props.version], () => {
  selection.value = undefined;
  launcher = undefined;
});
watch(() => props.cards, async cards => {
  if (!router || !cards.length) return;
  await nextTick();
  const saved = takeExtensionReturn(router, props.owner, props.course, props.version);
  if (!saved) return;
  window.scrollTo({ top: saved.scroll });
  buttons.get(saved.scope.key)?.focus({ preventScroll: true });
}, { immediate: true });
</script>

<template>
  <section
    v-if="cards.length"
    class="course-extensions"
    aria-label="拓展学习"
  >
    <h2>拓展学习</h2>
    <ul>
      <li
        v-for="card in cards"
        :key="card.extension_key"
        class="surface"
      >
        <h3>{{ card.title }}</h3>
        <button
          :ref="el => { if (el) buttons.set(card.extension_key, el as HTMLButtonElement); else buttons.delete(card.extension_key); }"
          class="secondary"
          type="button"
          :aria-label="'了解课程 · ' + card.title"
          @click="open(card, $event)"
        >
          了解课程
        </button>
      </li>
    </ul>
  </section>
  <CourseExtensionDialog
    v-if="selection && scope"
    :scope="scope"
    :title="selection.title"
    :proceed="proceed"
    allow-generation
    @close="close"
    @invalidated="emit('invalidated')"
  />
</template>

<style scoped>
h2 { margin:0 0 14px; font-size:18px; }
ul { padding:0; margin:0; list-style:none; display:grid; gap:14px; grid-template-columns:repeat(auto-fill,minmax(min(100%,190px),1fr)); }
li { display:flex; flex-direction:column; gap:12px; align-items:flex-start; justify-content:space-between; padding:18px; }
h3 { margin:0; font-size:16px; overflow-wrap:anywhere; }
li button { padding:5px 12px; min-height:36px; }
@container (max-width:460px) {
  ul { grid-template-columns:minmax(0,1fr); }
}
</style>
