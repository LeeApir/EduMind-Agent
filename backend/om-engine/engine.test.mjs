import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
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
const stages = ['outline', 'scene-content', 'scene-actions'];

function respond({ stage, user }, firstAction = 'spotlight') {
  switch (stage) {
    case 'outline':
      return {
        languageDirective,
        courseTitle: '单链表头插法',
        outlines: [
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
        ],
      };
    case 'scene-content':
      return sceneContent;
    case 'scene-actions': {
      // OM creates runtime element IDs, so bind the fixed actions to the IDs in its prompt.
      const targets = [...user.matchAll(/- id: "([^"]+)", type: "text", Content summary: "([^"]+)"/g)];
      assert.deepEqual(targets.map((match) => match[2]), [
        '第一次插入后：4 → NULL',
        '第二次插入后：7 → 4 → NULL',
      ]);
      return [
        { type: 'action', name: firstAction, params: { elementId: targets[0][1] } },
        { type: 'text', content: firstSpeech },
        { type: 'action', name: 'spotlight', params: { elementId: targets[1][1] } },
        { type: 'text', content: secondSpeech },
      ];
    }
    default:
      assert.fail(`Unexpected callback stage: ${stage}`);
  }
}

async function replay(context, reply) {
  const child = spawn(process.execPath, [engine, 'generate'], { stdio: ['pipe', 'pipe', 'inherit'] });
  context.after(() => child.kill());
  const closed = once(child, 'close');
  const output = createInterface({ input: child.stdout, crlfDelay: Infinity });
  const write = (message) => child.stdin.write(`${JSON.stringify(message)}\n`);
  const messages = [];

  write({ type: 'generate', goal, stageId });
  for await (const line of output) {
    const message = JSON.parse(line);
    messages.push(message);
    if (message.type === 'model_request') {
      write(reply(message));
    } else {
      child.stdin.end();
    }
  }

  return { messages, exitCode: (await closed)[0] };
}

function modelResponse(request, firstAction) {
  return {
    type: 'model_response', stage: request.stage, text: JSON.stringify(respond(request, firstAction)),
  };
}

test('produces an assembled slide and narration through the installed engine', { timeout: 5000 }, async (context) => {
  const { messages, exitCode } = await replay(context, modelResponse);
  assert.equal(exitCode, 0);
  assert.deepEqual(messages.map(({ type }) => type), [
    'model_request', 'model_request', 'model_request', 'result',
  ]);
  const [outlineRequest, contentRequest, actionsRequest, result] = messages;
  assert.deepEqual(messages.slice(0, 3).map(({ stage }) => stage), stages);
  assert.match(outlineRequest.system, /^# Scene Outline Generator/);
  assert.ok(outlineRequest.user.includes(goal));
  assert.match(contentRequest.system, /^# Slide Content Generator/);
  assert.ok(contentRequest.user.includes(title));
  assert.ok(contentRequest.user.includes('先设置新节点的 next，再赋值 head。'));
  assert.ok(contentRequest.user.includes(languageDirective));
  assert.match(actionsRequest.system, /^# Slide Action Generator/);
  assert.ok(actionsRequest.user.includes(`1. ${title} ← current`));
  assert.ok(actionsRequest.user.includes('2. 检查赋值顺序'));
  assert.ok(actionsRequest.user.includes(languageDirective));

  const { scene, outline } = result;
  assert.equal(result.courseTitle, '单链表头插法');
  assert.equal(result.languageDirective, languageDirective);
  assert.equal(outline.id, 'head-insertion-slide');
  assert.equal(scene.outlineId, outline.id);
  assert.equal(scene.title, title);
  assert.equal(scene.type, 'slide');
  assert.equal(scene.stageId, stageId);
  assert.equal(scene.order, 1);
  const elements = scene.content.canvas.elements;
  assert.deepEqual(elements.map(({ content }) => content), sceneContent.elements.map(({ content }) => content));
  assert.deepEqual(scene.actions.map(({ type }) => type), ['spotlight', 'speech', 'spotlight', 'speech']);
  assert.equal(scene.actions[0].elementId, elements[0].id);
  assert.equal(scene.actions[1].text, firstSpeech);
  assert.equal(scene.actions[2].elementId, elements[1].id);
  assert.equal(scene.actions[3].text, secondSpeech);
});

test('rejects play_video on a text element that accepts spotlight', { timeout: 5000 }, async (context) => {
  const spotlight = await replay(context, modelResponse);
  assert.equal(spotlight.exitCode, 0);
  const result = spotlight.messages.at(-1);
  assert.equal(result.type, 'result');
  const [target] = result.scene.content.canvas.elements;
  assert.equal(target.type, 'text');
  assert.equal(result.scene.actions[0].type, 'spotlight');
  assert.equal(result.scene.actions[0].elementId, target.id);

  const { messages, exitCode } = await replay(context, (request) => modelResponse(request, 'play_video'));
  assert.equal(exitCode, 1);
  assert.deepEqual(messages.map(({ type }) => type), [
    'model_request', 'model_request', 'model_request', 'error',
  ]);
  assert.deepEqual(messages.at(-1), { type: 'error', stage: 'assembly', code: 'generation_failed' });
});

for (const stage of stages) {
  test(`reports model callback failure at ${stage}`, { timeout: 5000 }, async (context) => {
    const { messages, exitCode } = await replay(context, (request) => (
      request.stage === stage ? { type: 'model_error', stage } : modelResponse(request)
    ));
    assert.equal(exitCode, 1);
    assert.deepEqual(messages.at(-1), { type: 'error', stage, code: 'model_callback_failed' });
    const expectedStages = stages.slice(0, stages.indexOf(stage) + 1);
    assert.deepEqual(
      messages.slice(0, -1).map(({ type, stage: requestStage }) => [type, requestStage]),
      expectedStages.map((requestStage) => ['model_request', requestStage]),
    );
  });
}

test('stops on malformed content before requesting actions', { timeout: 5000 }, async (context) => {
  const { messages, exitCode } = await replay(context, (request) => (
    request.stage === 'scene-content'
      ? { type: 'model_response', stage: request.stage, text: '{}' }
      : modelResponse(request)
  ));
  assert.equal(exitCode, 1);
  assert.deepEqual(messages.map(({ type, stage }) => [type, stage]), [
    ['model_request', 'outline'], ['model_request', 'scene-content'], ['error', 'scene-content'],
  ]);
  assert.equal(messages.at(-1).code, 'generation_failed');
});
