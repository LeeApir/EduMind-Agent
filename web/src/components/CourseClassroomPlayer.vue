<script setup lang="ts">
import { useLearningPosition } from '../lessons/learningPosition';
import type { ThreeBundle } from '../three-runtime/playback';
import { computed, defineAsyncComponent, onMounted, onBeforeUnmount, ref, watch } from 'vue';
import { bindWidgetChannel, playableActions, restoreWidget, widgetGuard } from './widget-channel';
import { plainText, completeCElement } from '../lessons/sceneText';
import type { SpeechPosition } from '../lessons/bookmark';
import speechBridge from './classroom-speech-position.js?raw';
import classroom from '../assets/openmaic/head-insertion.html.txt?raw';
import { codeLabTargets, type GeneratedClassroom, type ClassroomWidgetData } from '../api/freeCourses';
import toolbarStyles from './classroom-toolbar.css?inline';
import directoryScript from './classroom-scene-directory.js?raw';
import { expandedSlideBounds } from './classroom-slide-bounds';
import slideViewScript from './classroom-slide-view.js?raw';
import widgetScript from './classroom-widgets.js?raw';
import simulationTimeline from './classroom-simulation-timeline.js?raw';
import { simulationDocument } from './classroom-simulation-document';
import widgetStyle from './classroom-widgets.css?inline';

const CodeLabEditor = defineAsyncComponent(() => import('./CodeLabEditor.vue'));
const props = defineProps<{ resume?: SpeechPosition; artifact?: GeneratedClassroom; singleScene?: boolean; autoPlay?: boolean; captions?: boolean; codeExecution?: boolean; learningScope?: { owner: string; course: string }; learningVisible?: boolean }>();
const tracksLegacy = Boolean(props.learningScope);
const learningPosition = useLearningPosition(() => props.learningVisible ? props.learningScope : undefined, 'classroom');
let playingScene: string | undefined;
watch(() => props.learningVisible, visible => {
  playingScene = undefined;
  if (visible) void learningPosition.latest();
}, { immediate: true });
const emit = defineEmits<{
  speech: [position: SpeechPosition];
  finished: [];
  widgetError: [reason?: string];
  interact: [];
  navigate: [direction: 'previous' | 'next'];
  playback: [state: { mode: string; label: string; captions: boolean; restored: boolean }];
}>();
const playbackToken = crypto.randomUUID();
// The single-scene component is keyed by scene ID. Only use the preference
// at mount; toggling captions must not rebuild the playback document.
const initialPlay = props.autoPlay;
const restored = props.resume;
const firstScene = props.artifact?.scenes?.[0];
const actionIndex = (firstScene ? playableActions(firstScene) : []).findIndex(action =>
  !!action && typeof action === 'object' && 'type' in action && action.type === 'speech'
  && 'id' in action && action.id === restored?.id);
const settings = restoreWidget(firstScene, actionIndex);
const initialCaptions = props.captions !== false;
const framePermission = computed(() => props.singleScene ? "fullscreen 'none'" : 'fullscreen');
const frame = ref<HTMLIFrameElement>();
const codeScene = computed(() => {
  const scene = props.artifact?.scenes?.[0];
  return scene?.type === 'interactive' && scene.content.data.kind === 'code_lab' ? scene : undefined;
});
const codeLab = computed(() => {
  const data = codeScene.value?.content.data;
  return data?.kind === 'code_lab' ? data : undefined;
});
const teacherTarget = ref('');
const teacherNote = ref('');
const narrationMode = ref('idle');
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

function widgetDocument(id: string, title: string, data: Exclude<ClassroomWidgetData, { kind: 'simulation_html' | 'widget_html' | 'code_lab' }>, nonce: string, guard: string) {
  const simulation = data.kind === 'simulation' && Boolean(data.comparison);
  return `<!doctype html><html lang="zh-CN"${simulation ? ' data-classroom-simulation="comparison"' : ''}><meta charset="utf-8">
    <style>${widgetStyle}</style><main><h1 id="widget-title"></h1>
    <div id="exercise"></div><p role="status" id="status"></p><p id="teacher-note" aria-live="polite"></p></main>
    <script type="application/json" id="widget-data">${jsonScript({ id, title, data })}<\/script>
    <script nonce="${nonce}">${guard}
${simulation ? simulationTimeline : ''}
${widgetScript}<\/script></html>`;
}

const threeNeeded = computed(() => scenes.value.some(scene => scene.type === 'interactive'
  && scene.content.widgetType === 'visualization3d'));
const threeBundle = ref<ThreeBundle>();
const threeError = ref(false);
watch(threeNeeded, async needed => {
  if (!needed || threeBundle.value) return;
  try {
    const { default: bundle } = await import('virtual:edumind-three-runtime');
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(bundle.source));
    const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
    if (bundle.assetSet !== 'three-0.160.0-inline-v1' || hash !== bundle.sha256) throw new Error('Invalid runtime');
    threeBundle.value = bundle;
  } catch {
    threeError.value = true;
  }
}, { immediate: true });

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
      const guard = widgetGuard(scene, settings);
      if (data.kind === 'simulation_html' || data.kind === 'widget_html') {
        for (const hash of data.eventHashes) {
          if (/^[A-Za-z0-9+/]{43}=$/.test(hash)) eventHashes.add(`'sha256-${hash}'`);
        }
      }
      return {
        ...scene,
        actions: playableActions(scene).map(action => ({ ...action as object, widgetSceneId: scene.id })),
        content: {
          type: 'interactive',
          widgetType,
          html: data.kind === 'code_lab' ? '<!doctype html><title>编程练习讲解</title>'
            : data.kind === 'simulation_html' || data.kind === 'widget_html'
            ? simulationDocument(data.html, nonce, scene.id, guard, ['game', 'procedural-skill'].includes(widgetType), widgetType === 'visualization3d' ? threeBundle.value : undefined)
            : widgetDocument(scene.id, scene.title, data, nonce, guard),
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
  let document = bindWidgetChannel(classroom).replace('allow-scripts allow-forms allow-popups', 'allow-scripts');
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
    document = document.replace(end, 'this.finished=!0,this.update({mode:"idle"});edumindNotify("edumind:scene-finished");return');
    const show = 'n.sceneShown(t)},[n,t]';
    const speech = 'await Ps(rH(r),a)';
    const play = 'this.sequencer.play(t.actions??[])';
    if (![show, speech, play].every(marker => document.includes(marker))) {
      throw new Error('Classroom speech hooks unavailable');
    }
    document = document
      .replace(speech, 'await edumindSpeech(t,a,rH(r),Ps)')
      .replace(play, 'this.sequencer.play(edumindResume ? t.actions.slice(edumindResume.index) : t.actions??[])')
      .replace(show, () => `n.sceneShown(t);edumindController=n;${initialPlay || actionIndex >= 0 ? 'n.play()' : ''}},[n,t]`);
    if (settings.length) {
      // The child frame has its own opaque origin. Wait for OM to confirm the
      // attached frame loaded, then restore before it drains newer commands.
      const loaded = 'markLoaded(t){if(t!==this.frame)return;this.loaded=!0;';
      if (!document.includes(loaded)) throw new Error('Classroom widget load hook unavailable');
      document = document.replace(loaded, () => loaded + 'if(edumindSettings){for(const msg of edumindSettings)this.post(msg);edumindSettings=null;}');
    }
    const navigation = 'X&&(B.preventDefault(),h(X))';
    const controls = 'let I=t[i],E=a.stage?.name??"";';
    const captions = '[b,L]=(0,Ya.useState)(!0)';
    const startFocus = '"data-testid":"start-playback",autoFocus:!0';
    if (![navigation, controls, captions, startFocus].every(hook => document.includes(hook))) {
      throw new Error('Classroom player controls hook unavailable');
    }
    document = document
      .replace(navigation, 'X&&edumindNavigate(B,X)')
      // A new scene must not steal focus from the stable toolbar or directory.
      .replace(startFocus, '"data-testid":"start-playback",autoFocus:!1')
      .replace(captions, () => `[b,L]=(0,Ya.useState)(${initialCaptions})`)
      .replace(controls, () => `(0,Ya.useEffect)(()=>{
        edumindNotify("edumind:scene-playback",{mode:x,label:M,captions:b,restored:edumindRestoring});
        if(x==="playing")edumindRestoring=false;
      },[x,M,b]),(0,Ya.useEffect)(()=>{
        const receive=event=>{
          if(event.source!==parent||event.data?.token!==${JSON.stringify(playbackToken)})return;
          if(event.data.type==="edumind:pause")v.pause();
          if(event.data.type==="edumind:toggle-playback")v.toggle();
          if(event.data.type==="edumind:toggle-captions")L(value=>!value);
        };
        window.addEventListener("message",receive);
        return()=>window.removeEventListener("message",receive);
      },[v,L]);${controls}`);
  } else {
    const controls = 'let I=t[i],E=a.stage?.name??"";';
    if (!document.includes(controls)) throw new Error('Classroom player controls hook unavailable');
    document = document.replace(controls, () => `(0,Ya.useEffect)(()=>{
      const receive=event=>{
        if(event.source===parent&&event.data?.token===${JSON.stringify(playbackToken)}
          &&event.data.type==="edumind:pause")v.pause();
      };
      window.addEventListener("message",receive);
      return()=>window.removeEventListener("message",receive);
    },[v]);${tracksLegacy ? `(0,Ya.useEffect)(()=>{
      parent.postMessage({type:"edumind:legacy-playback",token:${JSON.stringify(playbackToken)},mode:x,scene:t[i]?.id},"*");
    },[x,t,i]);` : ''}${controls}`);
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
  if (threeNeeded.value && !threeBundle.value) return '';
  if ((needsCharts.value && !charts.value) || (cSamples.value.length && !highlightedCode.value)) return '';
  const nonce = props.artifact ? crypto.getRandomValues(new Uint32Array(4)).join('-') : '';
  const document = props.artifact ? privateDocument(props.artifact, nonce) : classroom;
  const singleSceneStyles = props.singleScene ? 'header:has(button[aria-expanded]), footer:has([data-testid="play-toggle"]) { display:none !important }' : '';
  const codeSceneStyles = codeScene.value ? '[data-testid="start-overlay"] { display:none !important }' : '';
  const scriptTag = nonce ? `<script nonce="${nonce}">` : '<script>';
  const bridge = props.singleScene ? `
    const edumindNotify = (type, data = {}) => parent.postMessage({type, ...data, token: ${JSON.stringify(playbackToken)}}, '*');
    function edumindCodeAction(action) {
      const scene = ${jsonScript({ id: codeScene.value?.id ?? null })}.id;
      if (!scene || action.widgetSceneId !== scene) return false;
      edumindNotify('edumind:code-guidance', {
        scene, action: action.type, target: action.target, content: action.content
      });
      return true;
    }
    let edumindController;
    let edumindRestoring = ${!initialPlay && actionIndex >= 0};
    let edumindSettings = ${settings ? jsonScript(settings) : 'null'};
    let edumindResume = ${actionIndex >= 0 && restored ? jsonScript({ id: restored.id, elapsed: restored.elapsed, index: actionIndex }) : 'null'};
    ${speechBridge}
    function edumindNavigate(event, direction) {
      // Keep scene shortcuts on the start overlay, and let exercise
      // controls keep their keys.
      const controls = 'button:not([data-testid=start-playback]),input,textarea,select,[contenteditable],video,audio,[role=slider],[role=radio]';
      if (event.defaultPrevented || event.target?.closest?.(controls)) return;
      event.preventDefault();
      edumindNotify('edumind:scene-navigate', {direction});
    }
    document.addEventListener('pointerdown', () => edumindNotify('edumind:scene-interact'), true);
    window.addEventListener('blur', () => setTimeout(() => {
      if (document.activeElement instanceof HTMLIFrameElement) edumindNotify('edumind:scene-interact');
    }, 0));

  ` : '';
  return document.replace('</head>', () =>
    `<style>${toolbarStyles}
${singleSceneStyles}
${codeSceneStyles}</style>${scriptTag}${directoryScript}\n${nonce ? slideViewScript : ''}\n${bridge}<\/script></head>`
  );
});

function closePlayerDirectory(event: MouseEvent) {
  if (event.target === frame.value) return;
  // The sandbox has an opaque origin. Only send the close command to this frame.
  frame.value?.contentWindow?.postMessage('edumind:close-scene-directory', '*');
}
function receivePlayback(event: MessageEvent) {
  if (event.source !== frame.value?.contentWindow || event.data?.token !== playbackToken) return;
  if (!props.singleScene) {
    if (props.learningVisible && event.data.type === 'edumind:legacy-playback') {
      const scene = event.data.mode === 'playing' ? event.data.scene : undefined;
      if (typeof scene === 'string' && scene !== playingScene && props.artifact?.scenes?.some(item => item.id === scene)) {
        learningPosition.record({ action: 'scene_playback', locator: { kind: 'classroom', scene } });
      }
      playingScene = typeof scene === 'string' ? scene : undefined;
    }
    return;
  }
  if (event.data.type === 'edumind:code-guidance') {
    const { scene, action, target, content } = event.data;
    const type = action === 'HIGHLIGHT_ELEMENT' ? 'widget_highlight'
      : action === 'ANNOTATE_ELEMENT' ? 'widget_annotation' : '';
    if (type && codeScene.value?.id === scene && codeLabTargets.includes(target)
      && codeScene.value?.actions.some(candidate => {
        const saved = candidate as { type: string; target?: string; content?: string };
        return saved.type === type && saved.target === target && saved.content === content;
      })) {
      teacherTarget.value = target;
      teacherNote.value = typeof content === 'string' ? content : '';
    }
  }
  if (event.data.type === 'edumind:widget-error') emit('widgetError', typeof event.data.reason === 'string' ? event.data.reason : undefined);
  if (event.data.type === 'edumind:speech' && typeof event.data.id === 'string'
    && Number.isFinite(event.data.elapsed) && event.data.elapsed >= 0) {
    emit('speech', { id: event.data.id, elapsed: event.data.elapsed });
  }
  if (event.data.type === 'edumind:scene-finished') emit('finished');
  if (event.data.type === 'edumind:scene-interact') emit('interact');
  if (event.data.type === 'edumind:scene-navigate' && ['previous', 'next'].includes(event.data.direction)) {
    emit('navigate', event.data.direction);
  }
  if (event.data.type === 'edumind:scene-playback' && typeof event.data.mode === 'string'
    && typeof event.data.label === 'string' && typeof event.data.captions === 'boolean') {
    narrationMode.value = event.data.mode;
    emit('playback', { mode: event.data.mode, label: event.data.label, captions: event.data.captions, restored: event.data.restored === true });
  }
}
function command(type: 'edumind:pause' | 'edumind:toggle-playback' | 'edumind:toggle-captions') {
  if (props.singleScene || (props.artifact && type === 'edumind:pause')) frame.value?.contentWindow?.postMessage({ type, token: playbackToken }, '*');
}
defineExpose({ command });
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
  <div
    v-if="codeLab && playerDocument"
    class="code-lab-stage"
  >
    <CodeLabEditor
      :key="codeScene?.id"
      :language="codeLab.language"
      :starter-code="codeLab.starterCode"
      :description="codeLab.description"
      :tests="codeLab.tests"
      :hints="codeLab.hints"
      :enabled="singleScene === true && codeExecution === true"
      :teacher-target="teacherTarget"
      :teacher-note="teacherNote"
    />
    <iframe
      v-if="singleScene"
      v-show="captions !== false && ['playing', 'paused'].includes(narrationMode)"
      ref="frame"
      class="code-lab-narration"
      :title="`${artifact?.title} · 编程练习讲解`"
      sandbox="allow-scripts"
      referrerpolicy="no-referrer"
      :srcdoc="playerDocument"
    />
  </div>
  <p v-else-if="threeNeeded && threeError" role="alert">
    三维本地资源不可用，请刷新后重试或切换其他场景。
  </p>
  <p
    v-else-if="chartError && needsCharts"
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
    :allow="framePermission"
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
.code-lab-stage { flex: 1; width: 100%; min-width: 0; min-height: 0; overflow: auto; }
.code-lab-narration { display: block; width: 100%; height: 108px; border: 0; }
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
