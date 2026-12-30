<script setup lang="ts">
import { nextTick, ref, watch } from 'vue';
import type { OpenHistoryTarget } from '../api/activityHistory';
import type { CourseIntent } from '../api/learningOverview';
import LearningActivityHistory from './LearningActivityHistory.vue';
import LearningOverview from './LearningOverview.vue';
import LearningProfile from './LearningProfile.vue';

export type AnalysisView = 'overview' | 'profile' | 'history';
const props = withDefaults(defineProps<{
  owner: string;
  view?: AnalysisView;
  historyAvailable?: boolean;
  profileAvailable?: boolean;
  timeZone?: string;
  active?: boolean;
  openHistoryTarget?: OpenHistoryTarget;
}>(), { view: 'overview', historyAvailable: true, profileAvailable: false, timeZone: '', active: true, openHistoryTarget: undefined });
const emit = defineEmits<{ navigate: [view: AnalysisView]; course: [intent: CourseIntent] }>();
const toolbar = ref<HTMLElement>();
const tabs = ref<HTMLElement>();

function keyboard(event: KeyboardEvent) {
  const links = [...(tabs.value?.querySelectorAll('button') ?? [])];
  const index = links.indexOf(event.target as HTMLButtonElement);
  if (index < 0) return;
  const next = { ArrowLeft: (index + links.length - 1) % links.length,
    ArrowRight: (index + 1) % links.length, Home: 0, End: links.length - 1 }[event.key];
  if (next === undefined) return;
  const target = links[next]!;
  const view = target.dataset.view as AnalysisView;
  event.preventDefault();
  emit('navigate', view);
  void nextTick(() => target.focus());
}

const openedOverview = ref(props.view === 'overview');
const openedProfile = ref(props.view === 'profile');
const openedHistory = ref(props.view === 'history');
watch(() => props.view, view => {
  if (view === 'overview') openedOverview.value = true;
  if (view === 'profile') openedProfile.value = true;
  if (view === 'history') openedHistory.value = true;
});
</script>

<template>
  <main
    v-show="active"
    class="learning-analysis"
  >
    <h1>学习分析</h1>
    <div class="analysis-toolbar">
      <nav
        ref="tabs"
        class="analysis-tabs"
        aria-label="学习分析页面"
        @keydown="keyboard"
      >
        <button
          type="button"
          data-view="overview"
          :aria-current="view === 'overview' ? 'page' : undefined"
          @click="$emit('navigate', 'overview')"
        >
          学习概览
        </button>
        <button
          v-if="profileAvailable"
          type="button"
          data-view="profile"
          :aria-current="view === 'profile' ? 'page' : undefined"
          @click="$emit('navigate', 'profile')"
        >
          学习画像
        </button>
        <button
          v-if="historyAvailable"
          type="button"
          data-view="history"
          :aria-current="view === 'history' ? 'page' : undefined"
          @click="$emit('navigate', 'history')"
        >
          学习记录
        </button>
        <span
          v-else
          aria-disabled="true"
        >学习记录</span>
      </nav>
      <div ref="toolbar" class="analysis-toolbar-filter" />
    </div>
    <LearningOverview
      v-if="openedOverview"
      v-show="view === 'overview'"
      :owner="owner"
      :time-zone="timeZone"
      :filter-target="toolbar"
      :active="active && view === 'overview'"
      @course="$emit('course', $event)"
    />
    <LearningProfile
      v-if="profileAvailable && openedProfile"
      v-show="view === 'profile'"
      :owner="owner"
      :time-zone="timeZone"
      :filter-target="toolbar"
      :active="active && view === 'profile'"
    />
    <div
      v-if="historyAvailable && openedHistory"
      v-show="view === 'history'"
    >
      <slot name="history">
        <LearningActivityHistory
          :owner="owner"
          :time-zone="timeZone"
          :active="active && view === 'history'"
          :open-target="openHistoryTarget"
        />
      </slot>
    </div>
  </main>
</template>

<style scoped>
.learning-analysis {
  max-width: 1260px;
  margin-inline: auto;
  padding: clamp(20px, 3vw, 38px) clamp(16px, 3vw, 40px);
  min-width: 0;
  color: var(--ink, #222e46);
}
.learning-analysis h1 { font-family: inherit; margin:0 0 12px; font-size:clamp(26px,3vw,34px); font-weight:750; line-height:1.35; }
.analysis-toolbar { display:flex; align-items:flex-end; justify-content:space-between; flex-wrap:wrap; gap:8px 14px; border-bottom:1px solid var(--line); margin-bottom:20px; }
.analysis-tabs { display:flex; gap:clamp(10px,2vw,24px); }
.analysis-toolbar-filter { min-width:0; width:min(100%,200px); }
.analysis-toolbar-filter:empty { display:none; }
.analysis-toolbar-filter :deep(.filters),.analysis-toolbar-filter :deep(.profile-picker) { margin:0 0 8px; }
.analysis-toolbar-filter :deep(.filters label),.analysis-toolbar-filter :deep(.profile-picker) { display:grid; gap:4px; width:100%; min-width:0; }
.analysis-toolbar-filter :deep(select) { width:100%; max-width:100%; min-width:0; }
@media(max-width:600px) {
  .analysis-toolbar-filter { flex:1 1 100%; width:100%; }
}
.analysis-tabs > * {
  padding: 10px 3px 12px;
  white-space: nowrap;
  font: inherit;
  border: 0;
  border-bottom: 3px solid transparent;
  color: var(--muted, #536078);
  background: transparent;
}
.analysis-tabs button[aria-current] { color: var(--accent, #354ab7); border-bottom-color: currentColor; font-weight: 650; }
.analysis-tabs span { opacity: .7; }
.analysis-tabs button:hover { color: var(--accent, #354ab7); }
.analysis-tabs button:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 2px; }
</style>
