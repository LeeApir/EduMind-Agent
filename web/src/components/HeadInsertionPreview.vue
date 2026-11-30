<script setup lang="ts">
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
</script>

<template>
  <iframe
    class="om-classroom"
    title="单链表头插法微课 · OpenMAIC 播放器"
    sandbox="allow-scripts"
    allow="fullscreen"
    referrerpolicy="no-referrer"
    :srcdoc="classroom"
  />
</template>

<style scoped>
.om-classroom {
  display: block;
  width: 100%;
  height: clamp(480px, 70vh, 900px);
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: white;
}
</style>
