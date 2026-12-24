<script setup lang="ts">
import type { StackFrame } from '../lessons/t127';
withDefaults(defineProps<{ frame: StackFrame; motion?: 'place' | 'lift'; tag?: string; showOutput?: boolean }>(), { motion: undefined, tag: undefined, showOutput: true });
</script>
<template>
  <figure :data-frame="frame.frame_id">
    <figcaption><b>{{ tag || frame.operation }}</b><code>count = {{ frame.values.length }}</code></figcaption>
    <svg
      viewBox="0 0 540 220"
      role="img"
      :aria-label="'从底到顶 ['+frame.values.join(', ')+']，栈顶 '+(frame.values.at(-1) ?? '为空')+(!showOutput || frame.popped===null?'':'，取出 '+frame.popped)"
    >
      <path
        d="M114 26 V189 Q114 197 122 197 H252 Q260 197 260 189 V26"
        fill="none"
        stroke="#93a9be"
        stroke-width="3"
      />
      <g
        v-for="slot in 3"
        :key="slot"
        :transform="'translate(124 '+(200-slot*50)+')'"
      >
        <text
          class="slot-index"
          x="143"
          y="25"
        >[{{ slot-1 }}]</text>
        <rect
          v-if="slot>frame.values.length"
          width="126"
          height="40"
          rx="7"
          fill="none"
          stroke="#b4c6d6"
          stroke-dasharray="4 4"
        />
      </g>
      <text
        x="187"
        y="217"
      >栈底</text>
      <g
        v-for="(value,i) in frame.values"
        :key="i+'-'+value"
        :transform="'translate(124 '+(150-i*50)+')'"
      >
        <g :class="{ place: motion==='place' && i===frame.values.length-1 }">
          <rect
            width="126"
            height="40"
            rx="7"
            :fill="value==='8' ? '#ffd09e' : '#c5e9da'"
            :stroke="i===frame.values.length-1 ? '#315f9b' : '#aac5be'"
          />
          <text
            class="value"
            x="63"
            y="28"
          >{{ value }}</text>
        </g>
        <text
          v-if="i===frame.values.length-1"
          x="-44"
          y="26"
        >栈顶 →</text>
      </g>
      <text
        v-if="!frame.values.length"
        x="187"
        y="174"
      >空栈</text>
      <g v-if="showOutput && frame.popped!==null">
        <rect
          x="340"
          y="77"
          width="150"
          height="97"
          rx="12"
          fill="#fff6e9"
          stroke="#e5c59d"
        />
        <text
          x="415"
          y="155"
        >取出值 · value</text>
        <g :class="{lift:motion==='lift'}">
          <rect
            x="352"
            y="90"
            width="126"
            height="40"
            rx="7"
            fill="#ffd09e"
          />
          <text
            class="value"
            x="415"
            y="118"
          >{{ frame.popped }}</text>
        </g>
      </g>
    </svg>
  </figure>
</template>
<style scoped>
figure{margin:0;padding:16px;background:#f3f7fc;border:1px solid #d7e2ee;border-radius:12px}
figcaption{display:flex;justify-content:space-between;gap:12px;color:#345a80}svg{display:block;width:100%;max-width:620px;margin:auto}
text{text-anchor:middle;fill:#23415f;font-size:15px}.slot-index{fill:#607487;font-size:12px}.value{font:700 24px ui-monospace,monospace}
.place{animation:place .45s ease-out}.lift{animation:lift .65s ease-in-out}
@keyframes place{from{transform:translateY(-65px);opacity:.4}}
@keyframes lift{from{transform:translate(-228px,10px)}40%{transform:translate(-228px,-52px)}}
@media(prefers-reduced-motion:reduce){.place,.lift{animation:none}}
</style>
