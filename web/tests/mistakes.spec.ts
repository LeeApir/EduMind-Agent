import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils';
import { routeLocationKey } from 'vue-router';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/quiz-followup.examples.json';
import type { MistakeGroup } from '../src/api/mistakes';
import MistakeBook from '../src/components/MistakeBook.vue';

function fixture(course: string) {
  const example = examples.find(item => item.path === '/api/mistakes' && 'groups' in item.response
    && item.response.groups.some(group => group.course_id === course));
  if (!example || !('groups' in example.response)) throw Error('Missing mistake fixture');
  return structuredClone(example.response.groups[0]) as MistakeGroup;
}

enableAutoUnmount(afterEach);
afterEach(() => vi.unstubAllGlobals());

it('applies intersecting filters and binds a topic to both course and version', async () => {
  const stack = fixture('stack');
  const banker = fixture('banker');
  const original = stack.entries[0]!;
  stack.entries.push(
    { ...original, course_version: 'v2', submission_id: 'v2-attempt', prompt: '新版同名知识点' },
    { ...original, submission_id: 'applied', difficulty: '常规应用', prompt: '常规应用错题' },
    { ...original, submission_id: 'judge', kind: 'judge', prompt: '判断题错题' },
  );
  banker.entries[0]!.topics = original.topics;
  banker.entries.push({
    ...banker.entries[0]!, question_id: 'copy', prompt: original.prompt, kind: 'single',
  });

  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ groups: [stack, banker] }));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' } });
  await flushPromises();
  const [course, topic, kind, difficulty, consolidated] = book.findAll('select');
  expect(consolidated!.element.value).toBe('false');
  expect(topic!.element.disabled).toBe(true);
  expect(book.findAll('.mistake-course-title').map(item => item.text())).toEqual(['栈与后进先出', '银行家算法']);
  expect(book.findAll('.mistake-course-count').map(item => item.text())).toEqual(['4 题', '2 题']);
  expect(book.findAll('li').filter(row => row.text().includes(original.prompt))).toHaveLength(2);

  await course!.setValue('stack');
  await topic!.setValue('v1:t0');
  await kind!.setValue('single');
  await difficulty!.setValue('基础理解');
  expect(book.findAll('li')).toHaveLength(1);
  expect(book.get('li').text()).toContain(original.prompt);
  expect(book.text()).toContain('答错 1 次');

  await course!.setValue('banker');
  expect(topic!.element.value).toBe('');
  await difficulty!.setValue('深入推理');
  expect(book.text()).toContain('没有符合筛选条件的错题');
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledWith('/api/mistakes?consolidated=false', expect.objectContaining({
    credentials: 'same-origin', cache: 'no-store', signal: expect.any(AbortSignal),
  }));
});

it.each([
  [401, '请登录后查看错题本', false],
  [403, '请登录后查看错题本', false],
  [404, '错题本内容已失效', true],
  [409, '错题本内容已失效', true],
  [503, '错题本读取失败', true],
] as const)('handles HTTP %s distinctly from an empty book', async (status, message, retry) => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ code: 'INTERNAL' }, { status }))
    .mockResolvedValueOnce(Response.json({ groups: [] }));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' } });
  await flushPromises();
  expect(book.text()).toContain(message);
  expect(book.text()).not.toContain('INTERNAL');
  expect(book.find('button').exists()).toBe(retry);
  if (retry) {
    await book.get('button').trigger('click');
    await flushPromises();
    expect(book.text()).toContain('没有待巩固的错题');
  }
});

it('clears the previous book and aborts and ignores a late response across identity changes', async () => {
  let resolveOld!: (response: Response) => void;
  const old = new Promise<Response>(resolve => { resolveOld = resolve; });
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ groups: [fixture('stack')] }))
    .mockReturnValueOnce(old)
    .mockResolvedValueOnce(Response.json({ groups: [fixture('banker')] }));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' } });
  await flushPromises();
  expect(book.get('summary').text()).toContain('栈与后进先出');
  await book.get('select').setValue('stack');

  await book.setProps({ owner: 'studentB' });
  expect(book.find('summary').exists()).toBe(false);
  expect(book.text()).toContain('正在读取错题记录');
  await book.setProps({ owner: null });
  expect(fetch.mock.calls[1]![1].signal.aborted).toBe(true);
  expect(book.text()).toContain('请登录后查看错题本');
  await book.setProps({ owner: 'studentC' });
  await flushPromises();
  resolveOld(Response.json({ groups: [fixture('stack')] }));
  await flushPromises();
  expect(book.get('summary').text()).toContain('银行家算法');
  expect(book.get('select').element.value).toBe('');
  expect(book.text()).not.toContain('栈与后进先出');
});

it('keeps status available when the default query is empty and discards an older filter response', async () => {
  let finishStale!: (response: Response) => void;
  const stale = new Promise<Response>(resolve => { finishStale = resolve; });
  const done = fixture('banker');
  done.entries[0]!.consolidated = true;
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ groups: [] }))
    .mockResolvedValueOnce(Response.json({ groups: [done] }))
    .mockReturnValueOnce(stale)
    .mockResolvedValueOnce(Response.json({ groups: [done] }));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' } });
  await flushPromises();
  expect(book.text()).toContain('没有待巩固的错题');
  const status = book.findAll('select')[4]!;
  await status.setValue('true');
  await flushPromises();
  expect(book.get('summary').text()).toContain('银行家算法');
  await status.setValue('false');
  await status.setValue('');
  await flushPromises();
  finishStale(Response.json({ groups: [fixture('stack')] }));
  await flushPromises();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/mistakes?consolidated=false', '/api/mistakes?consolidated=true',
    '/api/mistakes?consolidated=false', '/api/mistakes',
  ]);
  expect(fetch.mock.calls[2]![1].signal.aborted).toBe(true);
  expect(book.get('summary').text()).toContain('银行家算法');
});
it('opens the requested course without falling back to other courses for an empty filter', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ groups: [fixture('banker')] })));
  const book = mount(MistakeBook, {
    props: { owner: 'studentA' },
    global: { provide: { [routeLocationKey]: { name: 'mistakes', query: { course: 'stack' } } } },
  });
  await flushPromises();
  expect(book.get('select').element.value).toBe('stack');
  expect(book.findAll('.mistake-course')).toHaveLength(0);
  expect(book.text()).toContain('没有符合筛选条件的错题');
});
