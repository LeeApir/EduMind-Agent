import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { nativeGame } from './native-game.mjs';
import { nativeDiagram } from './widgets.mjs';
import { goal, stageId, title, languageDirective, sceneContent, firstSpeech, secondSpeech, outline, quizSpeech, fixedResponse, gameResponse, threeResponse, replay } from './replay.mjs';

for (const length of [1, 2, 4]) {
  test(`assembles all ${length} planned scenes with exactly ${1 + 2 * length} model calls`, { timeout: 5000 }, async (context) => {
    const planned = outline.slice(0, length);
    const { messages, calls, scenes, exitCode } = await replay(context, planned);
    assert.equal(exitCode, 0);
    assert.deepEqual(messages.at(-1), { type: 'result', sceneCount: length });
    assert.equal(calls.length, 1 + 2 * length);
    assert.equal(messages[1].type, 'plan');
    assert.equal(messages[1].languageDirective, languageDirective);
    assert.match(calls[0].system, /^# Scene Outline Generator/);
    assert.ok(calls[0].user.includes(goal));
    assert.deepEqual(scenes.map(({ outlineId, type, stageId: id, order, title: name }) =>
      [outlineId, type, id, order, name]),
    planned.map((item, index) => [item.id, item.type, stageId, index + 1, item.title]));
    assert.match(calls[1].system, /^# Slide Content Generator/);
    assert.match(calls[2].system, /^# Slide Action Generator/);
    assert.ok(calls[1].user.includes(languageDirective));
    assert.ok(calls[2].user.includes(`1. ${title} ← current`));
    const [slide] = scenes;
    const elements = slide.content.canvas.elements;
    assert.deepEqual(elements.map(({ content }) => content), sceneContent.elements.map(({ content }) => content));
    assert.equal(slide.actions[0].elementId, elements[0].id);
    assert.equal(slide.actions[3].text, secondSpeech);
    if (length > 1) {
      assert.match(calls[3].system, /^# Quiz Content Generator/);
      assert.match(calls[4].system, /^# Quiz Action Generator/);
      assert.ok(calls[4].user.includes(secondSpeech));
      assert.deepEqual(scenes[1].content.questions[0].answer, ['A']);
      assert.equal(scenes[1].actions[0].text, quizSpeech);
    }
    if (length > 2) assert.ok(calls[6].user.includes(quizSpeech));
  });
}

test('rejects play_video on a text element that accepts spotlight', { timeout: 5000 }, async (context) => {
  const planned = outline.slice(0, 1);
  const spotlight = await replay(context, planned);
  assert.equal(spotlight.exitCode, 0);
  const [scene] = spotlight.scenes;
  const [target] = scene.content.canvas.elements;
  assert.equal(target.type, 'text');
  assert.equal(scene.actions[0].elementId, target.id);

  const { messages, exitCode } = await replay(context, planned, (request) => fixedResponse(request, planned, 'play_video'));
  assert.equal(exitCode, 1);
  assert.deepEqual(messages.at(-1), {
    type: 'error', stage: 'assembly', sceneOrder: 1, code: 'generation_failed',
    diagnostic: { reason: 'INVALID_ACTION_TARGET', action: 1, field: 'elementId' },
  });
});

for (const [stage, sceneOrder] of [['outline', null], ['scene-content', 2], ['scene-actions', 2]]) {
  test(`reports a failed callback at ${stage} / ${sceneOrder}`, { timeout: 5000 }, async (context) => {
    const { messages, calls, scenes, exitCode } = await replay(context, outline, (request) => (
      request.stage === stage && request.sceneOrder === sceneOrder ? null : fixedResponse(request, outline)
    ));
    assert.equal(exitCode, 1);
    assert.deepEqual(messages.at(-1), { type: 'error', stage, sceneOrder, code: 'model_callback_failed' });
    assert.equal(calls.at(-1).sceneOrder, sceneOrder);
    assert.equal(scenes.length, sceneOrder === 2 ? 1 : 0);
  });
}

test('preflights every unsupported scene before generating any scene', { timeout: 5000 }, async (context) => {
  const planned = [outline[0], { ...outline[1], type: 'interactive', widgetType: 'game' }, {
    ...outline[2], type: 'pbl',
  }];
  const { messages, scenes, calls, exitCode } = await replay(context, planned);
  assert.equal(exitCode, 1);
  assert.deepEqual(messages[1].outlines.map(({ type }) => type), ['slide', 'interactive', 'pbl']);
  assert.deepEqual(messages[1].issues, [
    { order: 2, capability: 'interactive/game' }, { order: 3, capability: 'pbl' },
  ]);
  assert.equal(messages[1].outlines[1].widget_type, 'game');
  assert.equal(scenes.length, 0);
  assert.equal(calls.length, 1);
  assert.deepEqual(messages.at(-1), {
    type: 'error', stage: 'outline', sceneOrder: null, code: 'unsupported_scene_type',
  });
});

test('stops on malformed content and does not replace missing narration with a default', { timeout: 5000 }, async (context) => {
  const planned = outline.slice(0, 1);
  for (const [stage, value] of [['scene-content', {}], ['scene-actions', []]]) {
    const { messages, calls, exitCode } = await replay(context, planned, (request) => (
      request.stage === stage ? value : fixedResponse(request, planned)
    ));
    assert.equal(exitCode, 1);
    assert.equal(calls.at(-1).stage, stage);
    assert.deepEqual(messages.at(-1), { type: 'error', stage, sceneOrder: 1, code: 'generation_failed',
      diagnostic: stage === 'scene-content' ? { reason: 'EMPTY_CONTENT', field: 'content' }
        : { reason: 'MISSING_NARRATION', field: 'actions' },
    });
  }
});

function legacyCodeCheckpoint(planned) {
  return { outlines: planned.map((item, i) => ({ ...item, order: i + 1 })),
    languageDirective, courseTitle: title, startOrder: 1 };
}

test('resumes a legacy C checkpoint with the original prompts and pointer data', async (context) => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'code', widgetOutline: { language: 'c' },
  }];
  const result = await replay(context, planned, request => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') return '<!doctype html><html><body>widget</body></html>';
    assert.ok(request.user.includes('assign-next'));
    return [{ type: 'text', content: firstSpeech }];
  }, '用 C 语言教单链表头插法。从空链表依次插入 4 和 ７。', undefined, [], legacyCodeCheckpoint(planned));
  assert.equal(result.exitCode, 0, JSON.stringify(result.messages.at(-1)));
  assert.equal(result.calls.length, 2);
  assert.deepEqual(result.scenes[0].content, {
    type: 'interactive', widgetType: 'code', data: { kind: 'head_insertion', values: [4, 7] },
  });
});

test('preserves simulation markup and excludes invalid teacher presets', async (context) => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'simulation', widgetOutline: { concept: 'angle' },
  }];
  for (const presetValue of [30, 120]) {
    let source;
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-actions') return [{ type: 'text', content: '调节角度。' }];
      const configuration = {
        type: 'simulation', concept: '角度', description: '调节发射角度',
        variables: [{ name: 'angle', label: '角度', min: 0, max: 90, default: 45, unit: '°', code: 'ignored' }],
        presets: [{ name: '低角度', variables: { angle: presetValue } }],
      };
      source = `<!doctype html><html><body><button id="angle-btn" onclick="this.textContent = '30'">45</button>
        <script type="application/json" id="widget-config">${JSON.stringify(configuration)}</script>
        <script>document.title = '角度';</script></body></html>`;
      return source;
    });
    assert.equal(result.exitCode, 0);
    const { data } = result.scenes[0].content;
    assert.equal(data.kind, 'simulation_html');
    assert.equal(data.html, source);
    assert.deepEqual(data.targets, ['angle-btn']);
    assert.equal(data.eventHashes.length, 1);
    if (presetValue === 30) {
      assert.equal(data.variables[0].default, 45);
      assert.equal(data.variables[0].code, undefined);
    } else {
      assert.deepEqual(data.variables, []);
      assert.equal(data.teacherConfigWarning, 'SIMULATION_PRESET_INVALID');
    }
  }
});

test('keeps prescribed diagram nodes and rejects missing edge targets', async (context) => {
  const nodes = [{ id: 'start', label: '起点' }, { id: 'finish', label: '终点' }];
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'diagram', widgetOutline: { nodes },
  }];
  for (const [target, exit] of [['finish', 0], ['unknown', 1]]) {
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-actions') return [{ type: 'text', content: '顺着连线查看节点。' }];
      const config = { nodes, edges: [{ from: 'start', to: target, label: '下一步' }], revealOrder: ['start', 'finish'] };
      return `<!doctype html><html><script type="application/json" id="widget-config">${JSON.stringify(config)}</script></html>`;
    }, goal, undefined, [], {
      outlines: [{ ...planned[0], order: 1 }], courseTitle: title, languageDirective, startOrder: 1,
    });
    assert.equal(result.exitCode, exit);
    if (exit === 0) assert.deepEqual(result.scenes[0].content.data.revealOrder, ['start', 'finish']);
    else assert.equal(result.messages.at(-1).stage, 'scene-content');
  }
});

test('requires known interactive targets and state without auto-run', async (context) => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'code', widgetOutline: { language: 'c' },
  }];
  const goal = '用 C 语言教单链表头插法。从空链表依次插入 4 和 7。';
  for (const [name, params, exit] of [
    ['widget_highlight', { target: '#assign-next' }, 0],
    ['widget_reveal', { target: '#pointer-hint', content: '保留旧表头。' }, 0],
    ['widget_setState', { state: { showHint: true } }, 0],
    ['widget_annotation', { target: '#missing' }, 1],
    ['widget_setState', { state: { run: 'program' } }, 1],
    ['run', { type: 'widget_reveal', target: '#pointer-hint' }, 1],
  ]) {
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') return '<!doctype html><html><body>widget</body></html>';
      return [{ type: 'action', name, params }, { type: 'text', content: firstSpeech }];
    }, goal, undefined, [], legacyCodeCheckpoint(planned));
    assert.equal(result.exitCode, exit);
    if (exit === 0) assert.equal(result.scenes[0].actions[0].type, name);
    else assert.equal(result.messages.at(-1).stage, 'assembly');
  }
});

test('preflight never truncates an ambiguous head-insertion sequence', async (context) => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'code', widgetOutline: { language: 'c' },
  }];
  for (const suffix of ['插入 4 和 7，插入 8。', '插入 4 和 7.5。', '插入 4 到 7。', '插入 4 和 x。', '插入 4 和 0x7。']) {
    const result = await replay(context, planned, request => fixedResponse(request, planned), '用 C 教头插法。' + suffix,
      undefined, [], legacyCodeCheckpoint(planned));
    assert.equal(result.exitCode, 1);
    assert.equal(result.calls.length, 0);
    assert.deepEqual(result.messages[0].issues, [{ order: 1, capability: 'interactive/code/c' }]);
  }
});

test('loads mixed simulation controls from the HTML config and gives specific failures', async (context) => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'simulation',
    widgetOutline: { concept: '上下文切换', keyVariables: ['次数', '切换类型'] },
  }];
  const valid = {
    type: 'simulation', concept: '上下文切换',
    variables: [
      { name: 'count', label: '切换次数', min: 1, max: 100, default: 10 },
      { name: 'mode', label: '切换类型', default: 'thread',
        options: [{ value: 'process', label: '进程' }, { value: 'thread', label: '线程' }] },
    ],
    presets: [{ name: '进程对照', variables: { mode: 'process', count: 20 } }],
    comparison: { label: '示意开销', unit: '单位', note: '使用假设值，非实际测量。',
      input: 'count', choice: 'mode', rates: [4, 1] },
  };
  const html = (data, script = 'document.title = "对比";') => `<html><body>
    <div id="simulation-comparison"></div><script id='widget-config'
    type = 'application/json'>${JSON.stringify(data)}</script><script>${script}</script></body></html>`;
  const missingConfig = '<!doctype html><html><body><button id="simulation-comparison">比较</button>'
    + '<script>document.title = "示例";</script></body></html>';
  const optionalTags = '<!doctype html><title>仿真</title><main id="simulation-comparison"></main>'
    + '<script type="module">await Promise.resolve();</script>';
  const eventOnly = '<button id="simulation-comparison" onclick="this.textContent = \'已更新\'">比较</button>';
  const wrappedHtml = '生成的课件如下：\n```html\n' + eventOnly + '\n```\n以上为全部内容。';
  const noState = [missingConfig, optionalTags, eventOnly, wrappedHtml];
  const fixtures = [
    [html(valid), null],
    ...noState.map(reply => [reply, null]),
    ['生成中…', 'SIMULATION_HTML_INCOMPLETE'],
    ['<html><body><script>const value = 1;', 'SIMULATION_HTML_INCOMPLETE'],
    ['<html><body>missing</body></html>', 'SIMULATION_INLINE_SCRIPT_MISSING'],
    ['<script src="simulation.js"></script>', 'SIMULATION_INLINE_SCRIPT_MISSING'],
    [html(valid, 'function ('), 'SIMULATION_JS_SYNTAX_ERROR'],
    ['<script type="module">await ;</script>', 'SIMULATION_JS_SYNTAX_ERROR'],
    ['<script type="module">import "./simulation.js";</script>', 'SIMULATION_SCRIPT_IMPORT_UNSUPPORTED'],
    [html(null), null, 'SIMULATION_CONFIG_INVALID'],
    [html({ ...valid, variables: [valid.variables[0], { ...valid.variables[1], default: 'other' }] }),
      null, 'SIMULATION_VARIABLE_INVALID'],
    [html({ ...valid, presets: [{ name: '未知模式', variables: { mode: 'other' } }] }),
      null, 'SIMULATION_PRESET_INVALID'],
    [html({ ...valid, comparison: { ...valid.comparison, rates: [4] } }),
      null, 'SIMULATION_COMPARISON_INVALID'],
  ];
  for (const [reply, error, warning] of fixtures) {
    const output = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') {
        assert.match(request.system, /^# Simulation Widget Content Generator/);
        assert.match(request.user, /EduMind simulation playback contract/);
        return reply;
      }
      assert.match(request.user, /#simulation-comparison/);
      return [
        ...(noState.includes(reply) || warning ? [] : [
          { type: 'action', name: 'widget_setState', params: { state: { mode: 'process' } } },
        ]),
        { type: 'text', content: '观察切换类型如何影响示意结果。' },
      ];
    });
    if (error) {
      assert.equal(output.exitCode, 1);
      assert.equal(output.calls.length, 2);
      assert.deepEqual(output.messages.at(-1), {
        type: 'error', stage: 'scene-content', sceneOrder: 1, code: error,
      });
    } else {
      assert.equal(output.exitCode, 0, JSON.stringify(output.messages.at(-1)));
      const [scene] = output.scenes;
      assert.equal(scene.content.data.html, reply === wrappedHtml ? eventOnly : reply);
      if (noState.includes(reply) || warning) {
        assert.deepEqual(scene.content.data.variables, []);
        assert.equal(scene.content.data.teacherConfigWarning, warning);
      }
      else {
        assert.deepEqual(scene.content.data.variables[1], valid.variables[1]);
        assert.deepEqual(scene.actions[0].state, { mode: 'process' });
      }
    }
  }
});

test('refuses a partially normalized slide with an unknown element type', async context => {
  const planned = outline.slice(0, 1);
  const result = await replay(context, planned, request => {
    if (request.stage === 'scene-content') return {
      ...sceneContent, elements: [...sceneContent.elements, { type: 'unrecognized', id: 'private' }],
    };
    return fixedResponse(request, planned);
  });
  assert.equal(result.exitCode, 1);
  assert.deepEqual(result.messages.at(-1), {
    type: 'error', stage: 'scene-content', sceneOrder: 1, code: 'generation_failed',
    diagnostic: { reason: 'INVALID_ELEMENT', field: 'elements', element: sceneContent.elements.length + 1 },
  });
  assert.equal(result.calls.length, 2);
});

test('table numbers retain decimal notation or fail before actions are requested', async context => {
  const planned = outline.slice(0, 1);
  const table = {
    id: 'table', type: 'table', left: 100, top: 150, width: 600, height: 180,
    colWidths: [1], data: [[{ id: 'cell', text: 'RAW_TOKEN' }]],
    outline: { width: 1, style: 'solid', color: '#333' },
  };
  for (const [token, valid] of [
    ['1.23', true], ['1.2300', true], ['2.5e-3', true], ['9007199254740991', true],
    ['"a<b"', true], ['"x<y && y<z"', true],
    ['1.0000000000000001', false], ['1e-400', false], ['9007199254740992', false], ['9007199254740993', false],
    ['1e309', false],
  ]) {
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') {
        return JSON.stringify({ elements: [table] }).replace('"RAW_TOKEN"', token);
      }
      return [{ type: 'text', content: firstSpeech }];
    });
    assert.equal(result.exitCode, valid ? 0 : 1);
    if (valid) {
      const stored = result.scenes[0].content.canvas.elements[0].data[0][0].text;
      assert.equal(stored, token.startsWith('"') ? JSON.parse(token) : token);
    } else {
      assert.equal(result.calls.length, 2);
      assert.deepEqual(result.messages.at(-1).diagnostic, {
        reason: 'TABLE_NUMBER_PRECISION', element: 1, row: 1, cell: 1, field: 'text',
      });
    }
  }
  for (const content of [
    JSON.stringify({ elements: [table] }).replace('"text":"RAW_TOKEN"', '"text":"a","text":"b"'),
    JSON.stringify({ elements: [table] }).replace('"text":"RAW_TOKEN"', '"text":"unclosed'),
  ]) {
    const result = await replay(context, planned, request => request.stage === 'outline'
      ? fixedResponse(request, planned) : content);
    assert.equal(result.exitCode, 1);
    assert.equal(result.messages.at(-1).diagnostic.reason, 'TABLE_SOURCE_AMBIGUOUS');
  }
});

test('simulation teacher failures preserve only the action position, type and field', async context => {
  const planned = [{
    ...outline[0], type: 'interactive', widgetType: 'simulation', widgetOutline: { concept: 'angle' },
  }];
  const config = { type: 'simulation', concept: 'angle',
    variables: [{ name: 'angle', label: 'Angle', min: 0, max: 90, default: 45 }] };
  const html = '<button id="tilt" onclick="this.textContent=30">45</button>'
    + `<script type="application/json" id="widget-config">${JSON.stringify(config)}</script>`;
  for (const [name, params, reason, field] of [
    ['widget_highlight', { target: '#tilt' }, null, null],
    ['widget_setState', { state: { angle: 30 } }, null, null],
    ['widget_setState', { state: { angle: 91 } }, 'INVALID_ACTION_STATE', 'state'],
    ['widget_highlight', { target: '#PRIVATE_TARGET' }, 'INVALID_ACTION_TARGET', 'target'],
    ['widget_setState', { state: { privateVariable: 'PRIVATE_VALUE' } }, 'INVALID_ACTION_STATE', 'state'],
    ['widget_annotation', { target: '#tilt', content: 'x'.repeat(301) }, 'INVALID_ACTION_FIELDS', 'content'],
  ]) {
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') return html;
      return [{ type: 'text', content: firstSpeech }, { type: 'action', name, params }];
    });
    assert.equal(result.exitCode, reason ? 1 : 0);
    if (reason) {
      assert.deepEqual(result.messages.at(-1), {
        type: 'error', stage: 'assembly', sceneOrder: 1, code: 'generation_failed',
        diagnostic: { reason, field, action: 2, action_type: name },
      });
      assert(!JSON.stringify(result.messages.at(-1)).includes('PRIVATE'));
    }
  }
});

test('planning advertises installed limits and rejects disabled activities before content', async context => {
  const planned = [outline[0], ...['procedural-skill', 'code'].map((widgetType, index) => ({
    ...outline[index + 1], type: 'interactive', widgetType,
    widgetOutline: widgetType === 'code' ? { language: 'java' } : {},
  }))];
  const result = await replay(context, planned);
  assert.equal(result.calls.length, 1);
  assert.ok(result.calls[0].user.includes(goal));
  assert.match(result.calls[0].user, /Code widgets support Python or JavaScript/);
  assert.deepEqual(result.messages[1].issues, [
    { order: 2, capability: 'interactive/procedural-skill' },
    { order: 3, capability: 'interactive/code/java' },
  ]);
});

test('reports a non-text teacher narration without exposing its value', async context => {
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'simulation', widgetOutline: {} }];
  const result = await replay(context, planned, request => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') return '<button onclick="this.hidden=true">Go</button>';
    return [{ type: 'text', content: { text: 'PRIVATE' } }];
  });
  assert.equal(result.exitCode, 1);
  assert.deepEqual(result.messages.at(-1).diagnostic, {
    reason: 'INVALID_ACTION_FIELDS', action: 1, action_type: 'speech', field: 'content',
  });
});

test('native diagrams retain exact source and reject unusable documents before actions', async context => {
  const nodes = [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }];
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'diagram', widgetOutline: { nodes } }];
  const config = { nodes, edges: [{ from: 'a', to: 'b' }], revealOrder: ['a', 'b'] };
  const html = '<html><body><svg><text id="node-a">A</text><text id="node-b">B</text></svg>'
    + '<script id="widget-config" type="application/json">' + JSON.stringify(config) + '</script>'
    + '<script>document.onclick=()=>document.title="A";window.addEventListener("message", e=>document.title=e.data.type)</script></body></html>';
  const withoutControlScript = html.replace(/<script>.*?<\/script>/, '');
  const withoutConfig = html.replace(/<script id="widget-config".*?<\/script>/, '');
  const manyTargets = Array.from({ length: 257 }, (_, i) => '<p id="extra-' + i + '"></p>').join('');
  const withEdges = edges => html.replace(JSON.stringify(config), JSON.stringify({ ...config, edges }));
  const drawing = 'const svg=document.querySelector("svg");'
    + 'for(const label of ["A","B"]){'
    + 'const node=document.createElementNS("http://www.w3.org/2000/svg","text");'
    + 'node.textContent=label;svg.appendChild(node)}';
  const dynamic = withoutConfig.replace(/<svg>.*?<\/svg>/, '<svg></svg>')
    .replace('<script>', '<script>' + drawing);
  for (const [source, reason, field] of [
    [html, 'full'],
    [withoutConfig, 'basic'],
    [html.replace('document.onclick', 'document["onclick"]')
      .replace('addEventListener("message"', 'addEventListener("load"'), 'basic'],
    [dynamic, 'basic'],
    [dynamic.replace('</script>', ';fetch("/");</script>'), 'INVALID_WIDGET', 'src'],
    [html.replace('addEventListener("message"', 'addEventListener("load"'), 'basic'],
    [html.replace('e=>document.title=e.data.type', '()=>{}'), 'basic'],
    [html.replace('<script>', '<script type="module">'), 'full'],
    [html.replace(JSON.stringify(config), '{"nodes":[],"nodes": []}'), 'basic'],
    [html.replace(JSON.stringify(config), '{'), 'basic'],
    [html.replace('"label":"B"', '"label":"PRIVATE"'), 'basic'],
    [html.replace('"a","b"', '"a","a"'), 'basic'],
    [html.replace('id="node-b"', 'data-node="b"'), 'basic'],
    [html.replace('<text id="node-b">B</text>', '<defs><text id="node-b">B</text></defs>'), 'basic'],
    [withEdges([{ from: 'a', to: 'c' }]), 'basic'],
    [withEdges([{ from: 'a', to: 'a' }]), 'basic'],
    [withEdges([{ from: 'a', to: 'b', style: 'PRIVATE' }]), 'basic'],
    [withEdges([config.edges[0], config.edges[0]]), 'basic'],
    [withEdges([]), 'basic'],
    [html.replace('node-b', 'node-a'), 'DIAGRAM_DOM_ID', 'id'],
    [withoutControlScript, 'DIAGRAM_SCRIPT_MISSING', 'html'],
    [html.replace('<script>', '<script type="text/plain">'), 'DIAGRAM_SCRIPT_MISSING', 'html'],
    [html.replace('<svg>', '<script type="application/ld+json">{}</script><svg>'), 'full'],
    [html.replace('<script>', '<script nomodule>'), 'DIAGRAM_SCRIPT_TYPE', 'html'],
    [html.replace('()=>document.title', '(=>document.title'), 'DIAGRAM_SCRIPT_SYNTAX', 'html'],
    [html.replace('</body></html>', '<div id="'), 'DIAGRAM_HTML_INCOMPLETE', 'html'],
    [html.replace('</script></body>', '</body>'), 'DIAGRAM_HTML_INCOMPLETE', 'html'],
    [html.replace(/<svg>.*?<\/svg>/, '<div></div>'), 'DIAGRAM_INTERACTION', 'html'],
    [html.replace(/<script>.*?<\/script>/, '<script>const inert = 1;</script>'),
      'DIAGRAM_INTERACTION', 'html'],
    [html.replace('<svg>', '<style>@import "/lib.css";</style><svg>'), 'INVALID_WIDGET', 'src'],
    [html.replace('<svg>', '<script src="/lib"></script><svg>'), 'INVALID_WIDGET', 'src'],
    [withoutConfig.replace('<svg>', '<iframe></iframe><svg>'), 'INVALID_WIDGET', 'src'],
    [withoutControlScript.replace('</html>', '<iframe></iframe><div id="'), 'INVALID_WIDGET', 'src'],
    [html.replace('node-b', 'node-a').replace('</body>', '<script>fetch("/");</script></body>'),
      'INVALID_WIDGET', 'src'],
    [withoutConfig.replace('</body>', '<script>const = ;</script><script>fetch("/");</script></body>'),
      'INVALID_WIDGET', 'src'],
    [html.replace('</body>', '<script type="speculationrules">{}</script></body>'), 'INVALID_WIDGET', 'src'],
    [html.replace('</body>', '<script type="module">import x from "/lib";</script></body>'),
      'INVALID_WIDGET', 'src'],
    [html.replace('</svg>', '<script>fetch("/")</script></svg>'), 'INVALID_WIDGET', 'src'],
    [withoutControlScript.replace('</body>', manyTargets + '</body>'), 'SIZE_LIMIT', 'html'],
  ]) {
    const result = await replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') {
        assert.match(request.user, /Keep student interaction working/);
        return '前言\n```html\n' + source + '\n```\n';
      }
      if (reason === 'basic') assert.match(request.user, /only teacher narration/);
      return [
        { type: 'action', name: 'widget_setState', params: { state: { b: true } } },
        { type: 'action', name: 'widget_highlight', params: { target: '#missing' } },
        { type: 'action', name: 'widget_setState', params: { state: { missing: true } } },
        { type: 'action', name: 'widget_setState', params: { state: { constructor: true } } },
        { type: 'action', name: 'widget_highlight', params: { target: '#node-a' } },
        { type: 'text', content: '展示 B' },
      ];
    });
    if (!field) {
      assert.equal(result.exitCode, 0, JSON.stringify(result.messages.at(-1)));
      assert.equal(result.calls.length, 3);
      const { content: { data }, actions } = result.scenes[0];
      assert.equal(data.html, source);
      assert.equal(data.kind, 'widget_html');
      assert.deepEqual(actions.map(action => action.type),
        reason === 'basic' ? ['speech'] : ['widget_setState', 'widget_highlight', 'speech']);
      assert.equal(actions.at(-1).text, '展示 B');
      if (reason === 'basic') assert.equal(data.config, null);
      else assert.deepEqual(data.config.revealOrder, ['a', 'b']);
    } else {
      assert.equal(result.exitCode, 1, JSON.stringify(result.messages.at(-1)));
      assert.equal(result.calls.length, 2);
      assert.deepEqual(result.messages.at(-1).diagnostic, { reason, field });
      assert(!JSON.stringify(result.messages.at(-1)).includes('PRIVATE'));
    }
  }
  const hierarchy = { widgetOutline: { nodes: [nodes[0], { ...nodes[1], parentId: 'a' }] } };
  assert.notEqual(nativeDiagram(html, hierarchy).config, null);
  assert.equal(nativeDiagram(withEdges([{ from: 'b', to: 'a' }]), hierarchy).config, null);
  const silent = await replay(context, planned, request => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') return withoutConfig;
    return [{ type: 'action', name: 'widget_highlight', params: { target: '#node-a' } }];
  });
  assert.equal(silent.exitCode, 1);
  assert.deepEqual(silent.messages.at(-1).diagnostic, {
    reason: 'MISSING_NARRATION', field: 'actions',
  });
});

test('diagram admission distinguishes local bindings from restricted globals', () => {
  const check = code => nativeDiagram(`<html><body><svg><text id="node-a">A</text></svg>
    <script id="widget-config" type="application/json">{"nodes":[{"id":"a","label":"A"}],"edges":[],"revealOrder":["a"]}</script>
    <script>document.onclick=()=>{ ${code} };window.addEventListener("message",()=>{});</script>
    </body></html>`, { widgetOutline: {} });
  for (const name of ['open', 'openFlag', 'expanded']) {
    assert.equal(check(`const ${name} = true; document.hidden === ${name};`).kind, 'widget_html');
  }
  for (const code of [
    'const state = {open:false}; state.open = !state.open;',
    'if (document.getElementById("note").open) return;',
    'const panel = document.getElementById("note"); if (panel.open) return;',
    'const state = {panel:{open:true}}; if (state.panel.open) return;',
    'const state = {panel:{open:true}}; const panel = state.panel; if (panel.open) return;',
    'const data = {steps:[{location:"A"}]}; document.title = data.steps[0].location;',
    'const el = document.querySelector("details"); el.open = !el.open;',
    'if (document.querySelector("details")?.["open"]) return;',
  ]) assert.doesNotThrow(() => check(code), code);
  assert.doesNotThrow(() => check('function open() {} open(); /* fetch() */ const label = "window.open()";'));
  for (const code of [
    'const alias = window; const launch = alias.open; launch("/")',
    'const state = {panel: self}; const launch = state.panel.open; launch("/")',
    'const state = {panel: {open:true}}; state.panel.open("/")',
    'const el = document.querySelector("details"); el.open("/")',
    'let target = {}; target = window; const send = target.fetch;',
    'const target = {}; {const target = globalThis; const send = target.fetch;}',
    'const document = {querySelector: () => window}; const send = document.querySelector().fetch;',
    'document.defaultView.open("/")', 'window[`open`]("/")',
    'const w = window; w.open("/")', 'open("/")', 'window.open("/")', 'globalThis["open"]("/")', 'self.fetch("/")',
    'const open = false; window.open("/")', '{ const open = false; } open("/")',
    'location.href="/"', 'window.location="/"', 'new Worker("/")', 'new WebSocket("/")',
    'new XMLHttpRequest()', 'import("/lib")', 'eval("1")', 'Function("return 1")',
  ]) assert.throws(() => check(code), { field: 'src' }, code);
});

test('projects a code lab without delivering original HTML or the solution to actions', async context => {
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'code',
    widgetOutline: { language: 'javascript' } }];
  const config = { type: 'code', language: 'javascript', description: '计算总和',
    starterCode: 'function solution(s) { return ""; }',
    testCases: [{ id: 'a', input: '2 -3 5', expected: '4', description: '含负数' }],
    hints: ['保留符号'], solution: 'function solution(s) { return "PRIVATE_REFERENCE"; }' };
  const markup = `<script type="application/json" id="widget-config">${JSON.stringify(config)}</script>`;
  const html = '<html><body>PRIVATE_EDITOR' + markup + '</body></html>';
  const reply = (request, response, action) => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') return response;
    assert.match(request.user, /code-editor/);
    assert.doesNotMatch(request.user, /PRIVATE_REFERENCE|PRIVATE_EDITOR/);
    return [action, { type: 'text', content: '从代码区开始。' }];
  };
  const highlight = { type: 'action', name: 'widget_highlight', params: { target: '#code-editor' } };
  const accepted = await replay(context, planned, request => reply(request, html, highlight));
  assert.equal(accepted.exitCode, 0, JSON.stringify(accepted.messages.at(-1)));
  assert.deepEqual(accepted.scenes[0].content.data.tests, config.testCases);
  assert.equal(accepted.scenes[0].content.data.kind, 'code_lab');
  assert.doesNotMatch(JSON.stringify(accepted.scenes), /PRIVATE_REFERENCE|PRIVATE_EDITOR/);
  assert.deepEqual(accepted.messages.find(message => message.type === 'scene').codeSource,
    { html, solution: config.solution });
  for (const response of [html + markup, html.replace('solution(s)', 'solution(s, x)'),
    html.replace('solution(s)', 'solution(...s)')]) {
    const rejected = await replay(context, planned, request => reply(request, response, highlight));
    assert.equal(rejected.exitCode, 1);
    assert.equal(rejected.messages.at(-1).stage, 'scene-content');
    assert.deepEqual(rejected.messages.at(-1).diagnostic, { reason: 'INVALID_WIDGET', field: 'content' });
  }
  const state = { type: 'action', name: 'widget_setState', params: { state: { run: true } } };
  const rejected = await replay(context, planned, request => reply(request, html, state));
  assert.equal(rejected.exitCode, 1);
  assert.equal(rejected.messages.at(-1).stage, 'assembly');
});

test('new C code widgets fail at outline even for a valid old head-insertion goal', async context => {
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'code', widgetOutline: { language: 'c' } }];
  const result = await replay(context, planned, request => fixedResponse(request, planned),
    '用 C 教单链表头插法，从空表插入 4 和 7。');
  assert.equal(result.exitCode, 1);
  assert.equal(result.calls.length, 1);
  assert.deepEqual(result.messages[1].issues, [{ order: 1, capability: 'interactive/code/c' }]);
});

for (const [language, starterCode, solution] of [
  ['python', 'def solution(s):\n    pass', 'def solution(s):\n    return "PRIVATE_REFERENCE"'],
  ['javascript', 'function solution(s) {}', 'function solution(s) {\n  return "PRIVATE_REFERENCE";\n}'],
]) {
  test(`rejects a complete ${language} reference in public fields before requesting actions`, async context => {
    const planned = [{ ...outline[0], type: 'interactive', widgetType: 'code',
      widgetOutline: { language } }];
    const testCase = { id: 'example', input: 'sample', expected: '', description: '文本示例' };
    const config = { type: 'code', language, description: '填写函数', starterCode, solution,
      hints: ['可以从 return 语句开始。'], testCases: [testCase] };
    const generate = response => replay(context, planned, request => {
      if (request.stage === 'outline') return fixedResponse(request, planned);
      if (request.stage === 'scene-content') {
        return `<script type="application/json" id="widget-config">${JSON.stringify(response)}</script>`;
      }
      assert.doesNotMatch(request.user, /PRIVATE_REFERENCE/);
      return [{ type: 'text', content: firstSpeech }];
    });
    const clean = await generate(config);
    assert.equal(clean.exitCode, 0, JSON.stringify(clean.messages.at(-1)));
    assert.deepEqual(clean.scenes[0].content.data.hints, config.hints);
    for (const changed of [
      { hints: [`请参考：\n${solution.replaceAll('\n', '\r\n    ')}\n`] },
      { hints: solution.split('\n') },
      { description: solution },
      { starterCode: solution },
      { testCases: [{ ...testCase, input: solution.replace(/\s+/g, ' ') }] },
      { testCases: [{ ...testCase, expected: solution }] },
      { testCases: [{ ...testCase, description: solution }] },
    ]) {
      const rejected = await generate({ ...config, ...changed });
      assert.equal(rejected.exitCode, 1);
      assert.deepEqual(rejected.calls.map(({ stage }) => stage), ['outline', 'scene-content']);
      assert.deepEqual(rejected.scenes, []);
      const error = rejected.messages.at(-1);
      assert.equal(error.stage, 'scene-content');
      assert.deepEqual(error.diagnostic, { reason: 'INVALID_WIDGET', field: 'content' });
      assert.doesNotMatch(JSON.stringify(error), /PRIVATE_REFERENCE/);
    }
  });
}

test('game teacher listener admits DOM geometry and literal local animation only', () => {
  const template = readFileSync(new URL('./prompts/templates/game-content/system.md', import.meta.url), 'utf8');
  const start = template.indexOf("window.addEventListener('message', function(event)");
  assert.ok(start >= 0);
  const listener = template.slice(start, template.indexOf('```', start));
  const admit = script => nativeGame(gameResponse().replace('</body>', '<script>' + script + '</script></body>'),
    { widgetOutline: { gameType: 'puzzle' } });
  assert.equal(admit(listener).messageProfile, 'game-v1');
  assert.doesNotThrow(() => admit("const y = document.getElementById('swap').getBoundingClientRect().top;"));
  for (const script of [
    'window.top', 'const alias = window; alias.top', 'parent.postMessage(1,"*")', 'fetch("/")',
    'document.createElement("link")', 'document.createElement("style").textContent = "body{}"',
    listener.replace('rect.top', 'window.top'),
    listener.replace('@keyframes', '@import "/theme.css"; @keyframes'),
    listener.replace('opacity: 0', 'background:url(/icon)'),
    listener.replace('style.textContent =', 'style.textContent = location.hash +'),
    listener.replace('style.textContent =', 'style.textContent = document.title +'),
    listener + 'const other = style;',
  ]) assert.throws(() => admit(script), { field: 'src' });
});

test('native game preserves original markup and pins the checkpoint playback profile', async context => {
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'game',
    widgetOutline: { gameType: 'puzzle', challenge: '交换两个值' } }];
  const html = gameResponse();
  const action = { type: 'action', name: 'widget_highlight', params: { target: '#swap' } };
  const reply = (request, body = html, target = action) => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') {
      assert.match(request.system, /^# Educational Game Widget Generator/);
      assert.match(request.user, /Planned player challenge: 交换两个值/);
      return body;
    }
    assert.match(request.user, /#IDs/);
    assert.match(request.user, /swap/);
    assert.doesNotMatch(request.user, /onclick=/);
    return [target, { type: 'text', content: firstSpeech }];
  };
  const accepted = await replay(context, planned, request => reply(request));
  assert.equal(accepted.exitCode, 0, JSON.stringify(accepted.messages.at(-1)));
  const plan = accepted.messages[1];
  const [scene] = accepted.scenes;
  assert.equal(scene.content.widgetType, 'game');
  assert.equal(scene.content.data.messageProfile, 'game-v1');
  assert.equal(scene.content.data.html, html);
  assert.deepEqual(scene.content.data.targets.sort(), ['feedback', 'swap']);
  assert.equal(scene.content.data.eventHashes.length, 1);
  assert.equal(plan.outlines[0].game_type, 'puzzle');
  assert.match(plan.gameProfile, /^[a-f0-9]{64}$/);
  const checkpoint = { ...legacyCodeCheckpoint(planned), gameProfile: plan.gameProfile };
  const resumed = await replay(context, planned, request => reply(request), goal, undefined, [], checkpoint);
  assert.equal(resumed.exitCode, 0);
  assert.equal(resumed.messages[0].gameProfile, plan.gameProfile);
  const old = await replay(context, planned, request => reply(request), goal, undefined, [], legacyCodeCheckpoint(planned));
  assert.equal(old.exitCode, 1);
  assert.equal(old.calls.length, 0);
  assert.deepEqual(old.messages[0].issues, [{ order: 1, capability: 'interactive/game' }]);
  assert.equal(old.messages[0].outlines[0].game_type, undefined);

  for (const [source, field] of [
    [html.replace('id="feedback"', 'id="swap"'), 'id'],
    [html.replace('<body>', '<body><script src="assets/game.js"></script>'), 'src'],
    [html.replace('function swap() {', 'function swap() { localStorage.setItem("score", "1");'), 'src'],
    [html.replace('"gameType":"puzzle"', '"gameType":"card"'), 'data'],
  ]) {
    const rejected = await replay(context, planned, request => reply(request, source));
    assert.equal(rejected.exitCode, 1);
    assert.equal(rejected.calls.length, 2);
    assert.deepEqual(rejected.messages.at(-1).diagnostic, { reason: 'INVALID_WIDGET', field });
  }
  for (const attempted of [
    { type: 'action', name: 'widget_setState', params: { state: { score: 1 } } },
    { type: 'action', name: 'widget_highlight', params: { target: '#missing' } },
  ]) {
    const rejected = await replay(context, planned, request => reply(request, html, attempted));
    assert.equal(rejected.exitCode, 1);
    assert.equal(rejected.messages.at(-1).stage, 'assembly');
    assert.deepEqual(rejected.scenes, []);
  }
});

test('native three pins the original modules and rejects other dependencies', async context => {
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'visualization3d',
    widgetOutline: { visualizationType: 'geometry' } }];
  const html = threeResponse();
  const run = body => replay(context, planned, request => {
    if (request.stage === 'outline') return fixedResponse(request, planned);
    if (request.stage === 'scene-content') {
      assert.match(request.system, /^# 3D Visualization Content Generator/);
      return body;
    }
    return [{ type: 'text', content: firstSpeech }];
  });
  const accepted = await run(html);
  assert.equal(accepted.exitCode, 0, JSON.stringify(accepted.messages.at(-1)));
  assert.equal(accepted.scenes[0].content.data.html, html);
  assert.equal(accepted.scenes[0].content.data.assetSet, 'three-0.160.0-inline-v1');
  for (const source of [
    html.replace('three@0.160.0', 'three@0.161.0'),
    html.replace('controls/OrbitControls.js', 'loaders/GLTFLoader.js'),
    html.replace('document.getElementById', "import('three'); document.getElementById"),
    html.replace('document.getElementById', "fetch('/texture'); document.getElementById"),
  ]) {
    const rejected = await run(source);
    assert.equal(rejected.exitCode, 1);
    assert.equal(rejected.calls.length, 2);
    assert.equal(rejected.messages.at(-1).stage, 'scene-content');
  }
});

test('procedural mode selects the vocational outline and rejects no practice or disabled skill', async context => {
  const fallback = outline.slice(0, 1);
  const absent = await replay(context, fallback, request => {
    assert.match(request.system, /^# Task Engine Outline Generator/);
    return fixedResponse(request, fallback);
  }, goal, undefined, [], undefined, true);
  assert.equal(absent.exitCode, 1);
  assert.equal(absent.calls.length, 1);
  assert.deepEqual(absent.messages[1].issues, [{ order: 1, capability: 'procedural-skill-required' }]);
  const task = { procedureType: 'inspection', task: '复核数量', tools: ['订单'],
    steps: ['比对数量'], successCriteria: ['数量相符'], errorConsequences: ['漏核对会发错货'] };
  const planned = [{ ...outline[0], type: 'interactive', widgetType: 'procedural-skill', widgetOutline: task }];
  const disabled = await replay(context, planned);
  assert.equal(disabled.exitCode, 1);
  assert.equal(disabled.calls.length, 1);
  assert.deepEqual(disabled.messages[1].issues, [{ order: 1, capability: 'interactive/procedural-skill' }]);
});

test('missing vocational template fails before any model callback', async context => {
  const { sandbox } = await import('./prompt-check.mjs');
  const { rmSync } = await import('node:fs');
  const { join } = await import('node:path');
  const dir = sandbox();
  context.after(() => rmSync(dir, { recursive: true, force: true }));
  rmSync(join(dir, 'prompts/templates/task-engine-outlines/system.md'));
  const result = await replay(context, outline, request => fixedResponse(request, outline),
    goal, join(dir, 'engine.mjs'), [], undefined, true);
  assert.equal(result.exitCode, 1);
  assert.equal(result.calls.length, 0);
  assert.equal(result.messages.at(-1).code, 'required_template_unavailable');
  const ordinary = await replay(context, outline.slice(0, 1), request => fixedResponse(request, outline.slice(0, 1)),
    goal, join(dir, 'engine.mjs'));
  assert.equal(ordinary.exitCode, 0);
});

test('vocational prompt markers reach the actual outline request', async context => {
  const { sandbox, mark } = await import('./prompt-check.mjs');
  const { rmSync } = await import('node:fs');
  const { join } = await import('node:path');
  const dir = sandbox();
  context.after(() => rmSync(dir, { recursive: true, force: true }));
  mark(dir);
  const result = await replay(context, outline.slice(0, 1), request => {
    assert.match(request.system, /PROBE-task-engine-outlines/);
    assert.match(request.user, /USER-task-engine-outlines/);
    return fixedResponse(request, outline.slice(0, 1));
  }, goal, join(dir, 'engine.mjs'), [], undefined, true);
  assert.equal(result.exitCode, 1);
  assert.equal(result.calls.length, 1);
});

test('procedural practice rejects a checklist and accepts actual decision controls', async () => {
  const { nativeSkill } = await import('./native-skill.mjs');
  const task = { procedureType: 'inspection', task: '复核', tools: ['单据'], steps: ['核对数量'],
    successCriteria: ['数量相符'], errorConsequences: ['错误需重新检查'] };
  const config = { type: 'procedural-skill', task: task.task, description: '核对', tools: task.tools,
    steps: [{ id: 'step-1', title: '核对数量', description: '核对数量', tools: ['单据'], successCriteria: task.successCriteria }],
    successCriteria: task.successCriteria, errorConsequences: task.errorConsequences };
  const source = choice => `<html><body>${choice}
    <button id="step-1-control">核对</button><button id="reset-btn">复位</button>
    <p id="feedback-panel"></p><p id="state-panel">数量不符</p>
    <p id="progress-display">0</p><p id="success-criteria">待完成</p>
    <script type="application/json" id="widget-config">${JSON.stringify(config)}</script>
    <script>document.getElementById('step-1-control').onclick=()=>{
      const decision = document.getElementById('decision');
      const matched = decision?.value === '匹配';
      document.getElementById('feedback-panel').textContent = matched ? '核对完成' : '重新检查';
      document.getElementById('progress-display').textContent = matched ? '1' : '0';
    };
    document.getElementById('reset-btn').onclick=()=>document.getElementById('progress-display').textContent='0';
    window.addEventListener('message', event=>{});</script></body></html>`;
  const planned = { widgetOutline: task };
  assert.throws(() => nativeSkill(source('<input id="check" type="checkbox">'), planned), { field: 'html' });
  const valid = source('<select id="decision"><option>匹配</option><option>不匹配</option></select>');
  assert.equal(nativeSkill(valid, planned).html, valid);
});
