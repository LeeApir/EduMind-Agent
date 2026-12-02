<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue';
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
import type { OmClassroom } from '../api/freeCourses';
import toolbarStyles from './om-classroom-toolbar.css?inline';
import directoryScript from './om-scene-directory.js?raw';

const props = defineProps<{ artifact?: OmClassroom }>();
const frame = ref<HTMLIFrameElement>();
const manifestScript = /(<script type="application\/json" id="openmaic-classroom">)[\s\S]*?(<\/script>)/;
const configScript = /(<script type="application\/json" id="openmaic-player-config">)([\s\S]*?)(<\/script>)/;

function jsonScript(value: object) {
  return JSON.stringify(value).replaceAll('<', '\\u003c');
}

function privateDocument(artifact: OmClassroom, nonce: string) {
  // Use the bundled player and labels, with a fresh course manifest and no linked resources.
  const manifest = {
    stage: { name: artifact.title, language: artifact.language_directive },
    scenes: artifact.scenes ?? [artifact.scene],
    agents: [],
    mediaIndex: {},
  };
  const csp = [
    "default-src 'none'", `script-src 'nonce-${nonce}'`, "style-src 'unsafe-inline' data:",
    'img-src data:', 'font-src data:', "base-uri 'none'", "form-action 'none'",
  ].join('; ');
  return classroom
    .replace(manifestScript, (_match, start, end) => start + jsonScript(manifest) + end)
    .replace(configScript, (_match, start, json, end) => start + jsonScript({ strings: JSON.parse(json).strings }) + end)
    .replace(/<title>[^<]*<\/title>/, '<title>OpenMAIC</title>')
    .replace(/(<meta http-equiv="Content-Security-Policy" content=")[^"]*"/, (_match, start) => start + csp + '"')
    .replace('\n<script>', `\n<script nonce="${nonce}">`);
}

const playerDocument = computed(() => {
  const nonce = props.artifact ? crypto.getRandomValues(new Uint32Array(4)).join('-') : '';
  const document = props.artifact ? privateDocument(props.artifact, nonce) : classroom;
  const scriptTag = nonce ? `<script nonce="${nonce}">` : '<script>';
  return document.replace('</head>', () =>
    `<style>${toolbarStyles}</style>${scriptTag}${directoryScript}<\/script></head>`
  );
});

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
    :title="`${artifact?.title ?? '单链表头插法微课'} · OpenMAIC 播放器`"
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
