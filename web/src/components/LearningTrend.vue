<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue';
import type { OverviewCourse, OverviewDay } from '../api/learningOverview';

const props = defineProps<{ days: OverviewDay[]; courses: OverviewCourse[] }>();
const tooltip = useId();
const heading = useId();
const focused = ref<number>();
const hovered = ref<number>();
const dismissed = ref(false);
const pinned = ref(false);
const plot = ref<HTMLElement>();
const selected = ref(0);
const titles = computed(() => new Map(props.courses.map(course => [course.course_id, course.title])));
const peak = computed(() => props.days.reduce((max, day) => Math.max(max, Math.ceil(day.total / 4) * 4), 4));
const ticks = computed(() => [1, .75, .5, .25, 0].map(factor => factor * peak.value));
const active = computed(() => props.days[hovered.value ?? focused.value ?? selected.value]);
const breakdown = computed(() => Object.entries(active.value?.by_course ?? {})
  .map(([id, total]) => ({ id, title: titles.value.get(id) ?? '课程', total })));
const detailHovered = ref(false);
const detailFocused = ref(false);
const popup = computed(() => !dismissed.value
  && (pinned.value || detailHovered.value || detailFocused.value || focused.value !== undefined));

function shortDay(day: string) {
  return day.slice(5).split('-').map(Number).join('/');
}

function label(day: OverviewDay) {
  const names = Object.entries(day.by_course)
    .map(([id, total]) => (titles.value.get(id) ?? '课程') + ' ' + total + ' 道');
  return [day.day, day.total ? '共 ' + day.total + ' 道' : '无练习', ...names].join(' · ');
}

function keyboard(event: KeyboardEvent, index: number) {
  const last = props.days.length - 1;
  const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: last }[event.key];
  if (target === undefined) return;
  event.preventDefault();
  const next = Math.max(0, Math.min(target, last));
  plot.value?.querySelectorAll('button')[next]?.focus();
}

watch(() => props.days, async days => {
  const recent = days.map(day => day.total > 0).lastIndexOf(true);
  selected.value = recent < 0 ? Math.max(0, days.length - 1) : recent;
  hovered.value = focused.value = undefined;
  detailHovered.value = dismissed.value = pinned.value = false;
  await nextTick();
  const container = plot.value;
  const bar = container?.querySelectorAll('button')[selected.value];
  if (container && bar) container.scrollLeft = bar.offsetLeft - container.clientWidth / 2;
}, { immediate: true });
</script>

<template>
  <section
    class="surface learning-trend"
    :aria-labelledby="heading"
    @keydown.esc="dismissed = true; pinned = false"
  >
    <h2 :id="heading">
      学习趋势 · 每日练习量
    </h2>
    <p
      v-if="!active"
      class="muted"
    >
      暂无可查练习记录。
    </p>
    <template v-else>
      <div
        class="trend-detail"
        @mouseenter="detailHovered = true; dismissed = false"
        @mouseleave="detailHovered = false"
      >
        <button
          type="button"
          class="detail-summary"
          :aria-describedby="popup ? tooltip : undefined"
          @focus="detailFocused = true; dismissed = false"
          @blur="detailFocused = false"
          @click="pinned = !pinned; dismissed = !pinned"
        >
          {{ label(active) }}
        </button>
        <div
          v-if="popup"
          :id="tooltip"
          class="detail-popup"
          role="tooltip"
        >
          <strong>{{ active.day }} · {{ active.total ? '共 ' + active.total + ' 道' : '无练习' }}</strong>
          <ul v-if="breakdown.length">
            <li
              v-for="course in breakdown"
              :key="course.id"
            >
              <span>{{ course.title }}</span><b>{{ course.total }} 道</b>
            </li>
          </ul>
        </div>
      </div>
      <div class="trend-layout">
        <div
          class="trend-scale"
          aria-hidden="true"
        >
          <span
            v-for="tick in ticks"
            :key="tick"
          >{{ tick }}</span>
        </div>
        <div
          ref="plot"
          class="trend-scroll"
          @mouseleave="hovered = undefined"
        >
          <div
            class="trend-bars"
            :style="{ '--days': days.length }"
          >
            <button
              v-for="(day, index) in days"
              :key="day.day"
              type="button"
              class="trend-day"
              :tabindex="index === selected ? 0 : -1"
              :aria-label="label(day)"
              @mouseenter="hovered = index"
              @focus="focused = selected = index; hovered = undefined; dismissed = false"
              @blur="focused = undefined"
              @click="selected = index; hovered = undefined; dismissed = false; pinned = true"
              @keydown="keyboard($event, index)"
            >
              <span
                class="trend-column"
                aria-hidden="true"
              ><span
                class="trend-bar"
                :style="{ height: day.total / peak * 100 + '%' }"
              /></span>
              <span
                class="trend-date"
                aria-hidden="true"
              >{{ shortDay(day.day) }}</span>
            </button>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.learning-trend { min-width: 0; }
h2 { margin: 0 0 12px; font-size: 18px; }
.muted { color: var(--muted, #536078); }
.trend-detail { position: relative; margin-bottom: 12px; min-width: 0; }
.detail-summary {
  display: block; width: 100%; text-align: left;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  padding: 4px 0; color: var(--muted, #536078); border: 0; background: transparent; font: inherit;
}
.detail-popup {
  position: absolute; inset-inline-start: 0; top: 100%; z-index: 2;
  width: max-content; max-width: 100%; padding: 10px 14px;
  border: 1px solid var(--line, #dce2ed); border-radius: 8px;
  background: var(--surface, #fff); box-shadow: 0 6px 18px #222e4621;
  overflow-wrap: anywhere; font-size: 13px;
}
.detail-popup ul { margin: 6px 0 0; padding: 0; list-style: none; }
.detail-popup li { display: grid; grid-template-columns: minmax(0, 1fr) max-content; gap: 14px; }
.trend-layout { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px; }
.trend-scale {
  display: flex; flex-direction: column; justify-content: space-between;
  height: 154px; margin-top: -6px; text-align: right;
  font-size: 11px; color: var(--muted, #536078);
}
.trend-scroll { overflow: auto hidden; padding-block: 2px 4px; }
.trend-bars {
  position: relative; display: grid; grid-template-columns: repeat(var(--days), minmax(0, 1fr));
  min-width: max(100%, calc(var(--days) * 37px));
}
.trend-bars::before {
  content: ''; position: absolute; inset: 0 0 23px;
  border-top: 1px solid var(--line, #dce2ed); pointer-events: none;
  background: repeating-linear-gradient(to top, var(--line, #dce2ed) 0 1px, transparent 1px 25%);
}
.trend-day {
  position: relative; display: grid; justify-items: center; min-width: 0;
  grid-template-rows: 144px 23px; padding: 0 4px; border: 0; border-radius: 4px;
  background: transparent; color: var(--muted, #536078); cursor: pointer;
}
.trend-column { width: min(24px, 100%); height: 100%; display: flex; align-items: end; }
.trend-bar { width: 100%; border-radius: 4px 4px 0 0; background: #8596dd; }
.trend-date { align-self: center; font-size: 11px; white-space: nowrap; }
.trend-day:hover, .trend-day:focus-visible { background: #edf0ff72; }
.trend-day:hover .trend-bar, .trend-day:focus-visible .trend-bar { background: var(--accent, #354ab7); }
.trend-day:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: -2px; }
.detail-summary:focus-visible { outline: 2px solid var(--accent, #354ab7); outline-offset: 2px; }
</style>
