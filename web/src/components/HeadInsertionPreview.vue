<script setup lang="ts">
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
import toolbarStyles from './om-classroom-toolbar.css?inline';

const playerDocument = classroom.replace('</head>', () => `<style>${toolbarStyles}</style></head>`);
</script>

<template>
  <iframe
    class="om-classroom"
    title="单链表头插法微课 · OpenMAIC 播放器"
    sandbox="allow-scripts"
    allow="fullscreen"
    referrerpolicy="no-referrer"
    :srcdoc="playerDocument"
  />
</template>

<style scoped>
.om-classroom {
  display: block;
  width: 100%;
  height: max(380px, calc(100dvh - 81px));
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: white;
}
</style>
