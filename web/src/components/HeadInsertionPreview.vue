<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue';
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
import toolbarStyles from './om-classroom-toolbar.css?inline';
import directoryScript from './om-scene-directory.js?raw';

const frame = ref<HTMLIFrameElement>();
const playerDocument = classroom.replace('</head>', () =>
  `<style>${toolbarStyles}</style><script>${directoryScript}<\/script></head>`
);

function closePlayerDirectory(event: MouseEvent) {
  if (event.target === frame.value) return;
  // The sandbox has an opaque origin. Only send the close command to this frame.
  frame.value?.contentWindow?.postMessage('edumind:close-scene-directory', '*');
}
onMounted(() => document.addEventListener('click', closePlayerDirectory, true));
onBeforeUnmount(() => document.removeEventListener('click', closePlayerDirectory, true));
</script>

<template>
  <iframe
    ref="frame"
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
