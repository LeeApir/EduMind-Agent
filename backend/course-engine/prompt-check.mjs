import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync, cpSync, mkdirSync, mkdtempSync, readdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { fixedResponse, gameResponse, threeResponse, outline, replay } from './replay.mjs';

const root = import.meta.dirname;
const nodes = [{ id: 'process', label: '进程' }, { id: 'thread', label: '线程' }];
const widget = (widgetType, widgetOutline) => ({
  ...outline[0], id: widgetType, type: 'interactive', widgetType, widgetOutline,
});
const courses = [
  ['用 C 语言教单链表头插法。从空链表依次插入 4 和 7。',
    [outline[0], outline[1], widget('code', { language: 'python' })]],
  ['立体几何', [widget('visualization3d', { visualizationType: 'geometry' })]],
  ['两数排序练习', [widget('game', { gameType: 'puzzle', challenge: '交换两个值' })]],
  ['进程与线程的上下文切换', [
    widget('diagram', { nodes }), widget('simulation', { concept: '上下文切换' }),
  ].map(item => ({ ...item, title: '进程与线程', description: '比较切换', keyPoints: ['切换'] }))],
];

export async function capture(directory) {
  const records = [];
  for (const [goal, planned] of courses) {
    const cleanup = [];
    try {
      const result = await replay({ after: fn => cleanup.push(fn) }, planned, request => {
        const { stage, sceneOrder } = request;
        const item = planned[sceneOrder - 1];
        const kind = item?.widgetType ?? item?.type;
        const id = stage === 'outline' ? 'requirements-to-outlines'
          : stage === 'scene-content' ? kind + '-content' : item.type + '-actions';
        records.push({ id, ...request });
        if (!item) return { ...fixedResponse(request, planned), courseTitle: goal };
        if (!item.widgetType) return fixedResponse(request, planned);
        if (stage === 'scene-actions') return [{ type: 'text', content: item.title }];
        if (kind === 'visualization3d') return threeResponse();
        if (kind === 'game') return gameResponse();
        if (kind === 'code') return '<html><body><script type="application/json" id="widget-config">'
          + JSON.stringify({ type: 'code', language: 'python', description: '返回输入',
            starterCode: 'def solution(x):\n    pass', solution: 'def solution(x):\n    return x',
            testCases: [{ id: 't', input: 'x', expected: 'x', description: '一行输入' }], hints: [] })
          + '</script></body></html>';
        const config = kind === 'diagram'
          ? { nodes, edges: [{ from: 'process', to: 'thread', label: '包含' }], revealOrder: ['process', 'thread'] }
          : { type: 'simulation', concept: '上下文切换', variables: [] };
        return '<html><body><button id="toggle">比较</button><script type="application/json" id="widget-config">'
          + JSON.stringify(config) + '</script>'
          + (kind === 'simulation' ? '<script>document.title = "切换";</script>' : '<svg><text id="node-process">进程</text><text id="node-thread">线程</text></svg>'
            + '<script>toggle.onclick=()=>document.getElementById("node-thread").style.opacity=1;'
            + 'window.addEventListener("message",e=>document.title=e.data.type)</script>') + '</body></html>';
      }, goal, join(directory, 'engine.mjs'), ['--import', new URL('./replay-clock.mjs', import.meta.url).href]);
      assert.equal(result.exitCode, 0, JSON.stringify(result.messages.at(-1)));
      assert.equal(result.calls.length, 1 + 2 * planned.length);
    } finally {
      cleanup.forEach(fn => fn());
    }
  }
  return records;
}

export function mark(directory) {
  const prompts = join(directory, 'prompts');
  for (const id of readdirSync(join(prompts, 'templates'))) {
    appendFileSync(join(prompts, 'templates', id, 'user.md'), '\nUSER-' + id);
    appendFileSync(join(prompts, 'templates', id, 'system.md'), '\nPROBE-' + id);
  }
  appendFileSync(join(prompts, 'snippets/json-output-rules.md'), '\nPROBE-snippet');
}

export function verify(records) {
  for (const { id, system, user } of records) {
    assert.ok(system.includes('PROBE-' + id), id + ': template bypass');
    assert.ok(user.includes('USER-' + id), id + ': user template bypass');
    if (id === 'quiz-content') {
      assert.ok(system.includes('PROBE-snippet'), id + ': snippet bypass');
    }
  }
}

export function sandbox() {
  const directory = mkdtempSync(join(tmpdir(), 'course-check-'));
  for (const name of readdirSync(root).filter(name => name.endsWith('.mjs') || name === 'prompts')) {
    cpSync(join(root, name), join(directory, name), { recursive: true });
  }
  symlinkSync(join(root, 'node_modules'), join(directory, 'node_modules'));
  return directory;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const dir = sandbox();
  try {
    const check = () => JSON.parse(execFileSync(process.execPath, [join(dir, 'engine.mjs'), 'check'],
      { cwd: tmpdir(), stdio: ['ignore', 'pipe', 'pipe'] }));
    const expected = check().templates;
    const custom = join(dir, 'prompts/templates/custom-test');
    mkdirSync(custom);
    writeFileSync(join(custom, 'system.md'), 'Custom');
    writeFileSync(join(custom, 'user.md'), '{{topic}}');
    const loader = await import(pathToFileURL(join(dir, 'prompt-loader.mjs')));
    assert.deepEqual(loader.buildPrompt('custom-test', { topic: 'example' }), { system: 'Custom', user: 'example' });
    const defaults = await capture(dir);
    assert.throws(() => verify(defaults), /requirements-to-outlines: template bypass/);
    mark(dir);
    const records = await capture(dir);
    verify(records);
    for (const row of defaults) {
      assert.throws(() => verify([row]), new RegExp(row.id + ': template bypass'));
    }
    assert.deepEqual(new Set(records.map(row => row.id)), new Set(expected));
    rmSync(join(dir, 'prompts/snippets/json-output-rules.md'));
    assert.throws(check, /Snippet not found: json-output-rules/);
    rmSync(join(dir, 'prompts/templates/requirements-to-outlines/system.md'));
    assert.throws(check, /Incomplete EduMind template: requirements-to-outlines/);
    console.log('Custom ID, markers, bypass and missing files OK:', expected.join(', '));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
