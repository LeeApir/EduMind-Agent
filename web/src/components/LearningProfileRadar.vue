<script setup lang="ts">
import { computed } from 'vue';
import { abilities, type Axis } from '../api/learningProfile';

const props = defineProps<{ axes: Axis[] }>();
const cx = 180;
const cy = 138;
const radius = 87;

function point(index: number, distance: number) {
  const radians = (index * 60 - 90) * Math.PI / 180;
  return { x: cx + Math.cos(radians) * distance, y: cy + Math.sin(radians) * distance };
}

function coordinates(distance: number) {
  return props.axes.map((_, i) => {
    const { x, y } = point(i, distance);
    return x + ',' + y;
  }).join(' ');
}

const markers = computed(() => props.axes.map((axis, index) => ({
  axis, end: point(index, radius), label: point(index, radius + 29),
  mark: axis.plot_value === null ? null : point(index, radius * axis.plot_value),
})));
</script>

<template>
  <svg
    viewBox="0 0 360 278"
    role="img"
    :aria-label="'六维能力表现。' + markers.map(({ axis, mark }) => abilities[axis.ability] + ' ' +
      (mark ? axis.correct_count + ' / ' + axis.evidence_count + ' 答对' : '待评估')).join('，')"
    class="profile-radar"
  >
    <polygon
      v-for="ring in [1, 2, 3, 4]"
      :key="ring"
      :points="coordinates(radius * ring / 4)"
      class="grid"
    />
    <g
      v-for="marker in markers"
      :key="marker.axis.ability"
    >
      <line
        :x1="cx"
        :y1="cy"
        :x2="marker.end.x"
        :y2="marker.end.y"
        class="grid"
      />
      <text
        :x="marker.label.x"
        :y="marker.label.y - 3"
        text-anchor="middle"
      >{{ abilities[marker.axis.ability] }}</text>
      <text
        :x="marker.label.x"
        :y="marker.label.y + 13"
        text-anchor="middle"
        class="basis-label"
      >
        {{ marker.mark ? marker.axis.correct_count + ' / ' + marker.axis.evidence_count + ' 答对' : '待评估' }}
      </text>
    </g>
    <polygon
      v-if="markers.every(marker => marker.mark)"
      :points="markers.map(marker => `${marker.mark?.x},${marker.mark?.y}`).join(' ')"
      class="shape"
    />
    <g
      v-for="marker in markers"
      :key="'mark-' + marker.axis.ability"
    >
      <template v-if="marker.mark">
        <line
          :x1="cx"
          :y1="cy"
          :x2="marker.mark.x"
          :y2="marker.mark.y"
          class="mark-line"
        />
        <circle
          :cx="marker.mark.x"
          :cy="marker.mark.y"
          r="5"
          class="mark"
        />
      </template>
    </g>
  </svg>
</template>

<style scoped>
.profile-radar { display: block; width: 100%; max-width: 430px; margin-inline: auto; }
.grid { fill: none; stroke: var(--line, #dce2ed); }
.shape { fill: #354ab728; stroke: var(--accent, #354ab7); stroke-width: 1.4px; }
.mark { fill: var(--accent, #354ab7); stroke: white; stroke-width: 1.5px; }
.mark-line { stroke: var(--accent, #354ab7); stroke-width: 1.4px; }
text { fill: var(--ink, #222e46); font-size: 14px; font-weight: 600; }
.basis-label { fill: var(--muted, #536078); font-size: 11.5px; font-weight: 400; }
</style>
