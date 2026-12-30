import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import MistakeBook from '../src/components/MistakeBook.vue';
import PersonalizedPractice from '../src/components/PersonalizedPractice.vue';
import { practiceDimensions, type Dimension } from '../src/api/personalizedPractice';

const stack = { course_id: 'stack', course_version: 'v1', title: '栈' };
const banker = { course_id: 'banker', course_version: 'v2', title: '银行家算法' };
const prompt = { question_id: 'q1', version: 1, kind: 'fill', prompt: '下一步的安全进程是什么？' };
const snapshot = { exercise_id: 'exercise1', course_version: 'v2', generation: 1 };
const full = {
  question: prompt, result: 'incorrect', response: 'P0', reference: 'P1', explanation: 'P1 的需求可以满足。',
  topics: [{ id: 'safety', name: '安全序列', scene: 'scene1', chapter: null }],
  dimensions: { difficulty: '常规应用', importance: '核心', novelty: '条件变式', breadth: '单知识点' },
};
const entry = {
  origin: 'personalized', attempt_id: '3328dfc8-4055-4ef3-807a-a0dd336309a1',
  course_id: 'banker', course_version: 'v2', question_id: 'q1', version: 1, kind: 'fill',
  prompt: prompt.prompt, difficulty: '常规应用', topics: [{ id: 'safety', name: '安全序列' }],
  consolidated: false, incorrect_count: 1, revision: 1,
};

afterEach(() => vi.unstubAllGlobals());

it.each([true, false])('keeps one answer after weak fallback and unknown recovery (lost reply: %s)', async lost => {
  let phase = 'unknown';
  let saved = false;
  const writes: { path: string; data: Record<string, unknown>; key: string }[] = [];
  const exercise = (state: string) => ({ ...snapshot, state, auto_recovering: true,
    ...(state === 'failed' && { retryable: true }),
    ...(state === 'ready' && { question: prompt }),
    ...(state === 'submitted' && { feedback: full, preference_differences: ['difficulty'] }),
  });
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const target = new URL(url, 'http://fixture');
    const path = target.pathname;
    if (path === '/api/mistakes') {
      expect(target.searchParams.get('view')).toBe('mixed');
      return Response.json({ view: 'mixed', groups: saved ? [{ course_id: 'banker', title: banker.title, entries: [entry] }] : [] });
    }
    if (path === '/api/mistakes/personalized/' + entry.attempt_id) {
      return Response.json({ entry, attempts: [{ source: 'personalized', at: '2026-12-27T02:00:00Z', feedback: full }] });
    }
    if (path === '/api/personalized-practice') {
      return Response.json({ courses: [stack, banker], recent: saved ? [{
        ...snapshot, course_id: 'banker', mode: 'weak', topic_name: '安全序列', result: 'incorrect', submitted_at: '2026-12-27T02:00:00Z',
      }] : [] });
    }
    if (path === '/api/auth/session') {
      return Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' });
    }
    if (init?.method === 'POST') {
      const data = JSON.parse(init.body as string);
      writes.push({ path, data, key: new Headers(init.headers).get('Idempotency-Key') ?? '' });
      if (path.endsWith('/answer')) {
        phase = 'submitted';
        saved = true;
        return Response.json(exercise(phase));
      }
      if (path.endsWith('/continue')) {
        phase = lost ? 'running' : 'ready';
        if (lost) throw new TypeError('lost acknowledgement');
        return Response.json({ ...snapshot, state: 'running' }, { status: 202 });
      }
      if (!data.accept_course_basics) return Response.json({ code: 'NOT_READY' }, { status: 409 });
      return Response.json({ ...snapshot, state: 'running' }, { status: 202 });
    }
    if (path.endsWith('/exercise1')) return Response.json(exercise(phase));
    const course = path.includes('/stack/') ? stack : banker;
    return Response.json({
      ...course, topics: [{ id: course === stack ? 'lifo' : 'safety', name: course === stack ? '后进先出' : '安全序列' }],
      available_modes: ['smart', 'weak', 'challenge', 'custom'], generation_available: true, active: null,
    });
  });
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA', mixed: true } });
  const tab = (label: string) => book.findAll('[role=tab]').find(item => item.text() === label)!;
  await tab('个性化练习').trigger('click');
  const panel = book.get('.personalized-practice');
  const button = (label: string) => panel.findAll('button').find(item => item.text() === label)!;
  await flushPromises();
  await panel.get('.practice-scope select').setValue('stack');
  await flushPromises();
  await panel.findAll('.practice-scope select')[1]!.setValue('lifo');
  const custom = panel.get('button[aria-haspopup="dialog"]');
  await custom.trigger('click');
  const dialog = panel.get('dialog');
  expect(dialog.attributes('open')).toBeDefined();
  expect(dialog.text()).toContain('栈 · 后进先出');
  expect(dialog.findAll('.practice-dimensions select')).toHaveLength(4);
  await dialog.get('select').setValue('深入推理');
  await button('取消').trigger('click');
  expect(dialog.attributes('open')).toBeUndefined();
  expect(writes).toHaveLength(0);
  await custom.trigger('click');
  expect(dialog.get('select').element.value).toBe('');
  await dialog.trigger('cancel');
  await panel.get('.practice-scope select').setValue('banker');
  await flushPromises();
  await tab('全部错题').trigger('click');
  expect(panel.isVisible()).toBe(false);
  await tab('个性化练习').trigger('click');
  expect(panel.get('.practice-scope select').element.value).toBe('banker');
  expect(panel.text()).not.toContain('后进先出');
  expect(panel.findAll('.practice-scope select')[1]!.element.value).toBe('');
  await panel.get('input[value="weak"]').setValue(true);
  await panel.get('form').trigger('submit');
  await flushPromises();
  expect(panel.text()).toContain('缺少可核实的薄弱点');
  await button('从本课基础开始').trigger('click');
  await flushPromises();
  expect(writes.map(item => item.data)).toEqual([
    { mode: 'weak', course_version: 'v2', topic_id: null },
    { mode: 'weak', course_version: 'v2', topic_id: null, accept_course_basics: true },
  ]);
  await tab('全部错题').trigger('click');
  await tab('个性化练习').trigger('click');
  expect(writes).toHaveLength(2);
  expect(panel.text()).toContain('生成结果待核实');
  expect(panel.text()).not.toContain('继续生成');
  phase = 'failed';
  await button('查看进度').trigger('click');
  await flushPromises();
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  await button('继续生成').trigger('click');
  await flushPromises();
  if (lost) {
    expect(panel.text()).not.toMatch(/重试本次操作|继续生成|自动恢复中/);
    await button('重新读取进度').trigger('click');
    await flushPromises();
    expect(panel.text()).toContain('自动恢复中');
    phase = 'ready';
    await vi.advanceTimersByTimeAsync(1200);
    await flushPromises();
  }
  vi.useRealTimers();
  expect(panel.text()).not.toContain('自动恢复中');
  expect(writes.filter(item => item.path.endsWith('/continue'))).toHaveLength(1);
  expect(panel.text()).not.toContain(full.explanation);
  await panel.get('textarea').setValue('P0');
  await Promise.all([panel.get('form').trigger('submit'), panel.get('form').trigger('submit')]);
  await flushPromises();
  expect(writes.filter(item => item.path.endsWith('/answer'))).toHaveLength(1);
  expect(writes.every(item => item.key)).toBe(true);
  expect(panel.text()).toContain('练习反馈 · 错误');
  expect(panel.text()).toContain('常规应用（与偏好不同）');
  await button('返回选题').trigger('click');
  await flushPromises();
  await panel.get('.practice-recent button').trigger('click');
  await flushPromises();
  expect(panel.text()).toContain(full.explanation);
  await tab('全部错题').trigger('click');
  await book.get('.mistake-question').trigger('click');
  await flushPromises();
  expect(book.get('.mistake-detail').text()).toContain(full.explanation);
  book.unmount();
});


it.each<Dimension | 'all'>([...Object.keys(practiceDimensions) as Dimension[], 'all'])(
  'omits optional preferences cleared to unrestricted (%s)', async cleared => {
    const writes: unknown[] = [];
    vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
      if (path === '/api/personalized-practice') return Response.json({ courses: [banker], recent: [] });
      if (path === '/api/auth/session') {
        return Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' });
      }
      if (init?.method === 'POST') {
        writes.push(JSON.parse(String(init.body)));
        return Response.json(snapshot, { status: 202 });
      }
      if (path.endsWith('/exercise1')) return Response.json({ ...snapshot, state: 'unknown' });
      return Response.json({ ...banker, topics: [], available_modes: ['custom'], generation_available: true, active: null });
    }));
    const panel = mount(PersonalizedPractice, { props: { owner: 'studentA', embedded: true } });
    await flushPromises();
    await panel.get('.practice-scope select').setValue('banker');
    await flushPromises();
    const launcher = panel.get('button[aria-haspopup="dialog"]');
    const open = async () => {
      await launcher.trigger('click');
      const dialog = panel.get('dialog');
      expect(dialog.attributes('open')).toBeDefined();
      expect(dialog.findAll('select').map(field => field.element.selectedIndex)).toEqual([0, 0, 0, 0]);
      return dialog;
    };
    try {
      const dialog = await open();
      await dialog.get('select').setValue('常规应用');
      await dialog.get('button.secondary').trigger('click');
      expect(writes).toEqual([]);
      await open();
      const fields = Object.entries(practiceDimensions);
      for (const [index, [field, choices]] of fields.entries()) {
        const select = dialog.findAll('select')[index]!;
        await select.setValue(choices[1]);
        if (cleared === 'all' || cleared === field) {
          await select.setValue('');
          expect(select.element.selectedIndex).toBe(0);
        }
      }
      const confirm = dialog.get('button.primary');
      await Promise.all([confirm.trigger('click'), confirm.trigger('click')]);
      await flushPromises();
      expect(writes).toEqual([{
        mode: 'custom', course_version: 'v2', topic_id: null,
        preferences: Object.fromEntries(fields
          .filter(([field]) => cleared !== 'all' && field !== cleared)
          .map(([field, choices]) => [field, choices[1]])),
      }]);
      expect(panel.text()).toContain('生成结果待核实');
    } finally {
      panel.unmount();
    }
  },
);
