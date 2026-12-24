import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const engine = fileURLToPath(new URL('./engine.mjs', import.meta.url));
const goal = '空表依次插入 4 和 7，解释两次指针赋值顺序';
const stageId = 'head-insertion-replay';
const title = '头插时先接旧链，再更新表头';
const languageDirective = '用简体中文授课，保留 C 指针符号。';
const sceneContent = {
  elements: [
    {
      type: 'text', left: 60, top: 60, width: 880, height: 76,
      content: '<p>第一次插入后：4 → NULL</p>',
      defaultFontName: 'Microsoft YaHei', defaultColor: '#333333',
    },
    {
      type: 'text', left: 60, top: 160, width: 880, height: 76,
      content: '<p>第二次插入后：7 → 4 → NULL</p>',
      defaultFontName: 'Microsoft YaHei', defaultColor: '#333333',
    },
  ],
};

const firstSpeech = '插入 4 时，先将新节点的 next 指向原来的空表头，再把 head 更新为 4。';
const secondSpeech = '插入 7 时，先让 7 的 next 指向 4，再把 head 更新为 7，因此得到 7 → 4 → NULL。';
const outline = [
  {
    id: 'head-insertion-slide', type: 'slide', title,
    description: '展示两次头插时 head 和 next 的变化。',
    keyPoints: ['先设置新节点的 next，再赋值 head。'],
  },
  {
    id: 'head-insertion-quiz', type: 'quiz', title: '检查赋值顺序',
    description: '回顾头插步骤。', keyPoints: ['检查 next 与 head 的顺序。'],
    quizConfig: { questionCount: 1, difficulty: 'easy', questionTypes: ['single'] },
  },
  {
    id: 'head-insertion-recap', type: 'slide', title: '最终链表',
    description: '复盘节点连接。', keyPoints: ['7 → 4 → NULL'],
  },
  {
    id: 'head-insertion-exit', type: 'slide', title: '头插总结',
    description: '复核指针顺序。', keyPoints: ['先 next，后 head'],
  },
];
const quizSpeech = '请先想一想，插入 7 时应该先执行哪个赋值。';

function fixedResponse(request, planned, firstAction = 'spotlight') {
  const { stage, sceneOrder, user } = request;
  if (stage === 'outline') return { languageDirective, courseTitle: '单链表头插法', outlines: planned };
  const item = planned[sceneOrder - 1];
  if (item.type === 'quiz') {
    if (stage === 'scene-content') {
      return [{
        id: 'q1', type: 'single', question: '先赋值哪个指针？',
        options: ['next', 'head'], answer: ['A'], analysis: '先接旧链。', points: 1,
      }];
    }
    return [{ type: 'text', content: quizSpeech }];
  }
  if (stage === 'scene-content') return sceneContent;
  const targets = [...user.matchAll(/- id: "([^"]+)", type: "text", Content summary: "([^"]+)"/g)];
  assert.deepEqual(targets.map((match) => match[2]), [
    '第一次插入后：4 → NULL', '第二次插入后：7 → 4 → NULL',
  ]);
  return [
    { type: 'action', name: firstAction, params: { elementId: targets[0][1] } },
    { type: 'text', content: firstSpeech },
    { type: 'action', name: 'spotlight', params: { elementId: targets[1][1] } },
    { type: 'text', content: secondSpeech },
  ];
}

async function replay(context, planned, reply = (request) => fixedResponse(request, planned), inputGoal = goal, entry = engine, flags = [], checkpoint, taskEngineMode = false) {
  const child = spawn(process.execPath, [...flags, entry, 'generate'], { stdio: ['pipe', 'pipe', 'inherit'] });
  context.after(() => child.kill());
  const closed = once(child, 'close');
  const output = createInterface({ input: child.stdout, crlfDelay: Infinity });
  const write = (message) => child.stdin.write(`${JSON.stringify(message)}\n`);
  const messages = [];

  write({ type: 'generate', goal: inputGoal, stageId, checkpoint, taskEngineMode });
  for await (const line of output) {
    const message = JSON.parse(line);
    messages.push(message);
    if (message.type === 'model_request') {
      const response = reply(message);
      const { stage, sceneOrder } = message;
      write(response === null
        ? { type: 'model_error', stage, sceneOrder }
        : { type: 'model_response', stage, sceneOrder, text: typeof response === 'string' ? response : JSON.stringify(response) });
    } else if (message.type === 'result' || message.type === 'error') {
      child.stdin.end();
    }
  }

  const calls = messages.filter(({ type }) => type === 'model_request');
  const scenes = messages.filter(({ type }) => type === 'scene').map(({ scene }) => scene);
  return { messages, calls, scenes, exitCode: (await closed)[0] };
}

export { goal, stageId, title, languageDirective, sceneContent, firstSpeech, secondSpeech, outline, quizSpeech, fixedResponse, replay };

export function gameResponse(config = {
  type: 'game', gameType: 'puzzle', description: '按升序交换两个数',
  gameConfig: { controls: ['swap'], initialConditions: { values: [2, 1] }, successCondition: '1 → 2' },
}) {
  return `<!doctype html><html><body>
    <button id="swap" onclick="swap()">交换</button><output id="feedback">2 → 1</output>
    <script type="application/json" id="widget-config">${JSON.stringify(config)}</script>
    <script>
      function swap() { document.getElementById('feedback').textContent = '1 → 2'; }
      window.addEventListener('message', event => {
        if (event.data.type === 'HIGHLIGHT_ELEMENT') document.querySelector(event.data.target).classList.add('active');
      });
    </script></body></html>`;
}

export function threeResponse() {
  return `<!doctype html><html><body><button id="zoom">缩放</button>
    <script type="application/json" id="widget-config">{"type":"visualization3d","visualizationType":"geometry","description":"观察立体","objects":[{"id":"cube","type":"box"}],"interactions":[{"type":"orbit","target":"camera"}]}</script>
    <script type="importmap">{"imports":{"three":"/vendor/interactive/three@0.160.0/build/three.module.js","three/addons/":"/vendor/interactive/three@0.160.0/examples/jsm/"}}</script>
    <script type="module">
      import * as THREE from 'three';
      import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
      document.getElementById('zoom').onclick = () => {};
      window.addEventListener('message', event => {});
    </script></body></html>`;
}
