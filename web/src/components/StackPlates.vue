<script setup lang="ts">
import { useId } from 'vue';
import type { TeachingCue } from '../lessons/lesson';
defineProps<{ cue: TeachingCue; animate: boolean; stage?: boolean }>();
const plateId = useId();
</script>
<template>
  <figure
    class="plates"
    :class="{ 'plates--stage': stage }"
    :data-plates="cue.plates"
  >
    <figcaption v-if="!stage || cue.tag">
      {{ cue.tag || '一摞盘子' }}
    </figcaption>
    <svg
      :viewBox="stage ? '-7 -12 540 245' : '0 0 540 225'"
      role="img"
      :aria-label="cue.plates+' 只盘子叠在一起'+(cue.motion==='lift'?'，上面一只已取走':'')"
    >
      <defs>
        <g
          :id="plateId"
          stroke="#38516c"
          stroke-width="1.6"
        >
          <path
            d="M-88 0 Q-77 32 0 32 T88 0"
            fill="currentColor"
          />
          <ellipse
            rx="88"
            ry="23"
            fill="currentColor"
          />
          <ellipse
            rx="57"
            ry="13"
            fill="none"
            opacity=".35"
          />
        </g>
      </defs>
      <ellipse
        cx="225"
        cy="180"
        :rx="stage ? 143 : 135"
        :ry="stage ? 28 : 20"
        :fill="stage ? '#d8dfe8' : '#dce6ef'"
      />
      <ellipse
        v-if="stage && cue.plates === 1 && cue.motion !== 'lift'"
        class="plate-focus"
        cx="225"
        cy="150"
        rx="105"
        ry="33"
      />
      <use
        :href="'#' + plateId"
        transform="translate(225 145)"
        color="#afdccf"
      />
      <g
        v-if="cue.plates === 2 || cue.motion === 'lift'"
        :key="cue.id"
        :class="[cue.motion, { animate }]"
        color="#ffd09e"
      >
        <ellipse
          v-if="stage"
          class="plate-focus"
          cy="5"
          rx="105"
          ry="33"
        />
        <use :href="'#' + plateId" />
      </g>
      <g
        v-if="!stage || (cue.tag && cue.tag !== '后进先出')"
        :transform="'translate(322 '+(cue.plates===2 ? 102 : 145)+')'"
      >
        <path
          d="M0 0 H36"
          stroke="#315f9b"
        /><circle
          r="3"
          fill="#315f9b"
        />
        <text
          x="45"
          y="5"
          fill="#254c7e"
          font-size="15"
        >栈顶</text>
      </g>
    </svg>
  </figure>
</template>
<style scoped>
.plates{margin:0;padding:16px;background:#f3f7fc;border:1px solid #d7e2ee;border-radius:12px}
figcaption{font-weight:650;color:#345a80}.plates svg{display:block;width:100%;max-width:620px;margin:auto}
.plate-focus { fill:none; stroke:#4c63de; stroke-width:2; stroke-dasharray:4 5; }
.place{transform:translate(225px,102px)}.place.animate{animation:place .55s ease-out}
.lift{transform:translate(403px,40px)}.lift.animate{animation:lift .65s ease-in-out}
.plates--stage .lift { transform:translate(389px,54px); }
@keyframes place{from{transform:translate(403px,40px)}}
@keyframes lift{from{transform:translate(225px,102px)}}
@media(prefers-reduced-motion:reduce){.place.animate,.lift.animate{animation:none}}
</style>
