<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue';
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
import type { GeneratedClassroom, ClassroomWidgetData } from '../api/freeCourses';
import toolbarStyles from './classroom-toolbar.css?inline';
import directoryScript from './classroom-scene-directory.js?raw';
import { expandedSlideBounds } from './classroom-slide-bounds';
import slideViewScript from './classroom-slide-view.js?raw';
import widgetScript from './classroom-widgets.js?raw';
import simulationTimeline from './classroom-simulation-timeline.js?raw';
import { simulationDocument } from './classroom-simulation-document';
import widgetStyle from './classroom-widgets.css?inline';

const props = defineProps<{ artifact?: GeneratedClassroom; singleScene?: boolean; autoPlay?: boolean }>()
const emit = defineEmits<{ finished: []; interact: [] }>();
const playbackToken = crypto.randomUUID();;
const frame = ref<HTMLIFrameElement>();
const charts = ref('');
const chartError = ref(false);
const highlightedCode = ref<[string, string][] | null>(null);
const bundledHighlighter = 'createHighlighter:()=>Zae});function Zae(){return new Promise(function(){})}';
const bundledSlideRenderer = 'var qy=V(ie());function UF';
const manifestScript = /(<script type="application\/json" id="openmaic-classroom">)[\s\S]*?(<\/script>)/;
const configScript = /(<script type="application\/json" id="openmaic-player-config">)([\s\S]*?)(<\/script>)/;

function jsonScript(value: object) {
  return JSON.stringify(value).replaceAll('<', '\\u003c');
}

function plainText(markup: string) {
  // Decode the admitted rich text without mounting its elements.
  const template = document.createElement('template');
  template.innerHTML = markup;
  for (const line of template.content.querySelectorAll('br')) line.replaceWith('\n');
  for (const block of template.content.querySelectorAll('p, div, li, pre')) block.after('\n');
  return template.content.textContent?.trim() ?? '';
}

function completeCElement(element: unknown) {
  if (!element || typeof element !== 'object' || !('type' in element) || element.type !== 'text'
    || !('content' in element) || typeof element.content !== 'string'
    || !/#\s*include\b/.test(element.content) || !/\bmain\s*\(/.test(element.content)) return element;
  const source = plainText(element.content);
  if (!/^#\s*include\s*<stdio\.h>/m.test(source) || !source.startsWith('#')
    || !/\bint\s+main\s*\(/.test(source) || !source.endsWith('}')) return element;
  const lines = source.split('\n');
  if (lines.length > 200 || lines.some(line => line.length > 2000)) return element;

  const { content: _markup, ...box } = element;
  return {
    ...box,
    type: 'code',
    language: 'c',
    showLineNumbers: true,
    fontSize: 14,
    lines: lines.map((content, index) => ({ id: `c-line-${index + 1}`, content })),
  };
}

const scenes = computed(() => {
  const artifact = props.artifact;
  return (artifact?.scenes ?? (artifact ? [artifact.scene] : [])).map(scene => {
    if (scene.type !== 'slide') return scene;
    const { canvas } = scene.content;
    return {
      ...scene,
      content: {
        ...scene.content,
        canvas: { ...canvas, elements: canvas.elements.map(completeCElement) },
      },
    };
  });
});

const needsCharts = computed(() => {
  return scenes.value.some(scene => scene.type === 'slide' && scene.content.canvas.elements.some(element =>
    element && typeof element === 'object' && 'type' in element && element.type === 'chart'));
});

watch(needsCharts, async (needed) => {
  if (!needed || charts.value) return;
  chartError.value = false;
  try {
    const { default: runtime } = await import('echarts/dist/echarts.min.js?raw');
    if (/<\/script/i.test(runtime)) throw new Error('Invalid inline chart runtime');
    // The full distribution already registered its components. Adapt it to the
    // optional module slots expected by OpenMAIC's standalone renderer.
    charts.value = runtime + '\n;globalThis.__OPENMAIC_CHARTS__ = {' +
      'core:{init:globalThis.echarts.init,use(){}},charts:{},components:{},renderers:{},features:{}};';
  } catch {
    chartError.value = true;
  }
}, { immediate: true });

const cSamples = computed(() => {
  const slides = scenes.value.filter(scene => scene.type === 'slide');
  const unique: string[] = [];
  for (const scene of slides) {
    for (const element of scene.content.canvas.elements) {
      if (!element || typeof element !== 'object' || !('type' in element) || element.type !== 'code'
        || !('language' in element) || !/^c$/i.test(String(element.language))
        || !('lines' in element) || !Array.isArray(element.lines)) continue;
      unique.push(element.lines.map((line: { content: string }) => line.content).join('\n'));
    }
  }
  return unique;
});

watch(cSamples, async (samples, _previous, onCleanup) => {
  let active = true;
  onCleanup(() => { active = false; });
  highlightedCode.value = null;
  if (!samples.length) return;
  try {
    const { highlightC } = await import('./classroom-code-highlighting');
    const prepared = await highlightC(samples);
    if (active) highlightedCode.value = prepared;
  } catch {
    if (active) highlightedCode.value = [];
  }
}, { immediate: true });

function widgetDocument(id: string, title: string, data: Exclude<ClassroomWidgetData, { kind: 'simulation_html' }>, nonce: string) {
  const simulation = data.kind === 'simulation' && Boolean(data.comparison);
  return `<!doctype html><html lang="zh-CN"${simulation ? ' data-classroom-simulation="comparison"' : ''}><meta charset="utf-8">
    <style>${widgetStyle}</style><main><h1 id="widget-title"></h1>
    <div id="exercise"></div><p role="status" id="status"></p><p id="teacher-note" aria-live="polite"></p></main>
    <script type="application/json" id="widget-data">${jsonScript({ id, title, data })}<\/script>
    <script nonce="${nonce}">${simulation ? simulationTimeline : ''}
${widgetScript}<\/script></html>`;
}

function privateDocument(artifact: GeneratedClassroom, nonce: string) {
  // Use the bundled player and labels, with a fresh course manifest and no linked resources.
  const eventHashes = new Set<string>();
  const manifest = {
    stage: { name: artifact.title, language: artifact.language_directive },
    scenes: scenes.value.map(scene => {
      if (scene.type === 'slide') {
        const { canvas } = scene.content;
        const bounds = expandedSlideBounds(canvas);
        if (!bounds) return scene;
        return {
          ...scene,
          content: { ...scene.content, canvas: { ...canvas, edumindPlaybackBounds: bounds } },
        };
      }
      if (scene.type === 'quiz') return {
        ...scene,
        content: {
          ...scene.content,
          questions: scene.content.questions.map(question => ({
            ...question,
            question: plainText(question.question),
            analysis: question.analysis === undefined ? undefined : plainText(question.analysis),
            options: question.options?.map(option => ({ ...option, label: plainText(option.label) })),
          })),
        },
      };
      if (scene.type !== 'interactive') return scene;
      const { widgetType, data } = scene.content;
      if (data.kind === 'simulation_html') {
        for (const hash of data.eventHashes) {
          if (/^[A-Za-z0-9+/]{43}=$/.test(hash)) eventHashes.add(`'sha256-${hash}'`);
        }
      }
      return {
        ...scene,
        actions: scene.actions.map(action => ({ ...action as object, widgetSceneId: scene.id })),
        content: {
          type: 'interactive',
          widgetType,
          html: data.kind === 'simulation_html'
            ? simulationDocument(data.html, nonce, scene.id)
            : widgetDocument(scene.id, scene.title, data, nonce),
        },
      };
    }),
    agents: [],
    mediaIndex: {},
  };
  const csp = [
    "default-src 'none'", `script-src 'nonce-${nonce}'`, "style-src 'unsafe-inline' data:",
    'img-src data:', 'font-src data:', "base-uri 'none'", "form-action 'none'", "frame-src 'none'",
    eventHashes.size ? `script-src-attr 'unsafe-hashes' ${[...eventHashes].join(' ')}` : "script-src-attr 'none'",
  ].join('; ');
  let document = classroom.replace('allow-scripts allow-forms allow-popups', 'allow-scripts');
  const highlights = highlightedCode.value;
  if (highlights?.length) {
    // The fixed standalone export replaces Shiki with a never-settling stub.
    // Supply precomputed C markup through its existing codeToHtml interface.
    document = document
      .replace(bundledHighlighter, () => `createHighlighter:()=>Zae});function Zae(){
        const html = new Map(JSON.parse(document.getElementById("edumind-c-highlights").textContent));
        return Promise.resolve({
          getLoadedLanguages: () => ["c"],
          codeToHtml: (source, { lang }) => lang.toLowerCase() === "c" ? html.get(source) ?? "" : "",
        });
      }`)
      .replace('</head>', () => `<script type="application/json" id="edumind-c-highlights">${jsonScript(highlights)}<\/script></head>`);
  }
  if (props.singleScene) {
    // Hook the fixed upstream controller's natural completion. A manual pause
    // does not reach this branch. The renderer and sequencer remain upstream.
    const end = 'this.finished=!0,this.update({mode:"idle"});return';
    if (!document.includes(end)) throw new Error('Classroom player completion hook unavailable');
    document = document.replace(end, () => `this.finished=!0,this.update({mode:"idle"});parent.postMessage({type:"edumind:scene-finished",token:${JSON.stringify(playbackToken)}},"*");return`);
    if (props.autoPlay) {
      const show = 'n.sceneShown(t)},[n,t]';
      if (!document.includes(show)) throw new Error('Classroom player start hook unavailable');
      document = document.replace(show, 'n.sceneShown(t);n.play()},[n,t]');
    }
  }
  return document
    // Wrap the fixed standalone renderer and leave its element and action rendering intact.
    .replace(bundledSlideRenderer, 'var qy=V(ie());zF=globalThis.edumindWrapSlide(qy,zF);function UF')
    .replace(manifestScript, (_match, start, end) => start + jsonScript(manifest) + end)
    .replace(configScript, (_match, start, json, end) => start + jsonScript({ strings: JSON.parse(json).strings }) + end)
    .replace(/<title>[^<]*<\/title>/, '<title>OpenMAIC</title>')
    .replace(/(<meta http-equiv="Content-Security-Policy" content=")[^"]*"/, (_match, start) => start + csp + '"')
    .replace('\n<script>', `\n<script nonce="${nonce}">`)
    .replace('</head>', () => needsCharts.value
      ? `<script nonce="${nonce}">${charts.value}<\/script></head>` : '</head>');
}

const playerDocument = computed(() => {
  if ((needsCharts.value && !charts.value) || (cSamples.value.length && !highlightedCode.value)) return '';
  const nonce = props.artifact ? crypto.getRandomValues(new Uint32Array(4)).join('-') : '';
  const document = props.artifact ? privateDocument(props.artifact, nonce) : classroom;
  const singleSceneStyles = props.singleScene ? 'header button[aria-expanded], footer [data-testid="previous"], footer [data-testid="next"], footer > div:has([data-testid="counter"]) { display:none !important }' : '';
  const scriptTag = nonce ? `<script nonce="${nonce}">` : '<script>';
  const bridge = props.singleScene ? `
    const notify = type => parent.postMessage({type, token: ${JSON.stringify(playbackToken)}}, '*');
    document.addEventListener('pointerdown', () => notify('edumind:scene-interact'), true);
    window.addEventListener('blur', () => setTimeout(() => {
      if (document.activeElement instanceof HTMLIFrameElement) notify('edumind:scene-interact');
    }, 0));

  ` : '';
  return document.replace('</head>', () =>
    `<style>${toolbarStyles}
${singleSceneStyles}</style>${scriptTag}${directoryScript}\n${nonce ? slideViewScript : ''}\n${bridge}<\/script></head>`
  );
});

function closePlayerDirectory(event: MouseEvent) {
  if (event.target === frame.value) return;
  // The sandbox has an opaque origin. Only send the close command to this frame.
  frame.value?.contentWindow?.postMessage('edumind:close-scene-directory', '*');
}
function receivePlayback(event: MessageEvent) {
  if (!props.singleScene || event.source !== frame.value?.contentWindow || event.data?.token !== playbackToken) return;
  if (event.data.type === 'edumind:scene-finished') emit('finished');
  if (event.data.type === 'edumind:scene-interact') emit('interact');
}
onMounted(() => {
  document.addEventListener('click', closePlayerDirectory, true);
  window.addEventListener('message', receivePlayback);
});
onBeforeUnmount(() => {
  document.removeEventListener('click', closePlayerDirectory, true);
  window.removeEventListener('message', receivePlayback);
});
</script>

<template>
  <p
    v-if="chartError && needsCharts"
    role="alert"
  >
    图表组件未能读取，请刷新后重试。
  </p>
  <iframe
    v-else-if="playerDocument"
    ref="frame"
    class="course-classroom-player"
    :title="`${artifact?.title ?? '单链表头插法微课'} · OpenMAIC 播放器`"
    sandbox="allow-scripts"
    allow="fullscreen"
    referrerpolicy="no-referrer"
    :srcdoc="playerDocument"
  />
  <p
    v-else
    role="status"
  >
    正在准备课堂。
  </p>
</template>

<style scoped>
.course-classroom-player {
  display: block;
  width: 100%;
  height: max(380px, calc(100dvh - 81px));
  box-sizing: border-box;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: white;
}
</style>
