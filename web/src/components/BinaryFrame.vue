<script setup lang="ts">
import type { BinarySearchFrame } from '../api/freeCourses';
defineProps<{ frame: BinarySearchFrame; values: string[] }>();
</script>
<template>
  <figure
    class="bs-frame"
    :data-frame="frame.frame_id"
  >
    <figcaption><span>目标 <b>{{ frame.target }}</b></span><span>候选区间 <b>[{{ frame.left }},{{ frame.right }}]</b></span></figcaption>
    <div class="bs-array">
      <div
        v-for="(value,i) in values"
        :key="i"
        class="bs-slot"
      >
        <span class="bs-mid">{{ frame.mid === i ? 'mid = '+i : '' }}</span>
        <strong :class="{ excluded: i < frame.left || i > frame.right, compared:i === frame.mid && frame.phase === 'compare', found:i === frame.mid && frame.phase === 'found' }">{{ value }}</strong>
        <small>[{{ i }}]</small>
        <span
          class="bs-interval"
          :class="{ candidate:i >= frame.left && i <= frame.right }"
        />
        <span class="bs-endpoint">{{ i === frame.left ? 'left = '+i : '' }}</span>
        <span class="bs-endpoint">{{ i === frame.right ? 'right = '+i : '' }}</span>
      </div>
    </div>
    <p v-if="frame.phase==='found'">
      <code>return {{ frame.returned }}</code>
    </p>
    <p v-else-if="frame.phase==='narrowed'">
      <code>{{ frame.updated_endpoint==='right' ? 'right = mid - 1 = '+frame.right : 'left = mid + 1 = '+frame.left }}</code>
    </p>
    <p v-else-if="frame.mid!==null">
      <code>{{ values[frame.mid] }} {{ frame.comparison==='greater' ? '>' : '&lt;' }} {{ frame.target }}</code>
    </p>
    <p v-else>
      mid 尚未计算
    </p>
  </figure>
</template>
<style scoped>
.bs-frame{margin:0;padding:clamp(12px,3vw,32px);background:#f3f7fc;border:1px solid #d7e2ee;border-radius:12px;color:#233b55}
figcaption{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}b,.bs-array{font-family:ui-monospace,monospace}
.bs-array{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));max-width:620px;margin:26px auto 10px;text-align:center}
.bs-slot{min-width:0}.bs-slot>*{display:block}.bs-mid,.bs-endpoint{min-height:1.5em;font-size:clamp(.65rem,1.5vw,.85rem);color:#2054a0;font-weight:650}
.bs-slot strong{margin:3px;padding:10px 0;background:white;border:2px solid #b3c8de;border-radius:7px;font-size:clamp(1.1rem,2vw,1.7rem);transition:background .2s,color .2s}
.bs-slot .compared{background:#ffedbc;border-color:#a96b00}.bs-slot .found{background:#cef3db;border-color:#26794d}.bs-slot .excluded{color:#69798a;background:#e5eaf0;border-color:#d8e0e8}
.bs-interval{height:4px;margin:7px 0}.candidate{background:#265fc4}.bs-frame p{margin:10px 0 0;color:#405975;font-size:.9rem}
@media(prefers-reduced-motion:reduce){.bs-slot strong{transition:none}}
</style>
