<script setup lang="ts">
import { stackPlan } from '../lessons/t127';
import { binaryValues } from '../lessons/t131';
import StackPlates from './StackPlates.vue';

defineProps<{ kind: 'stack' | 'binary' }>();
const plateCue = stackPlan.cues[1]!;
</script>

<template>
  <div class="course-preview">
    <StackPlates
      v-if="kind === 'stack'"
      :cue="plateCue"
      :animate="false"
    />
    <figure
      v-else
      class="search-preview"
      role="img"
      aria-label="升序数组 [2, 5, 8, 12, 16]，候选下标 0 到 1"
    >
      <figcaption><span>目标 <b>5</b></span><span>候选区间 <b>[0,1]</b></span></figcaption>
      <div class="preview-array">
        <div
          v-for="(value, index) in binaryValues"
          :key="value"
          :class="{ candidate: index < 2 }"
        >
          <strong>{{ value }}</strong>
          <small>[{{ index }}]</small>
        </div>
      </div>
    </figure>
  </div>
</template>

<style scoped>
.course-preview { display:grid; place-items:center; height:172px; border:1px solid var(--line); border-radius:9px; background:#edf2fa; }
.course-preview :deep(.plates) { display:grid; place-items:center; width:100%; height:100%; padding:0; border:0; background:transparent; }
.course-preview :deep(.plates figcaption) { display:none; }
.course-preview :deep(.plates svg) { width:min(365px,100%); max-height:160px; }
.search-preview { width:min(350px,100%); margin:0; padding:0 12px; font-family:ui-monospace,monospace; }
.search-preview figcaption { display:flex; flex-wrap:wrap; justify-content:space-between; gap:4px 8px; font-size:12px; }
.preview-array { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:5px; margin-top:9px; text-align:center; }
.preview-array strong { display:grid; place-items:center; min-height:44px; border:1px solid #ced8e8; border-radius:6px; background:#e5eaf2; color:#536078; font-size:22px; }
.preview-array .candidate strong { border-color:#4d63bc; background:#fff; color:var(--ink); }
.preview-array small { display:block; margin-top:4px; color:var(--muted); }
</style>
