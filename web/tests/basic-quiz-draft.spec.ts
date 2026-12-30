import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import contract from '../../docs/api/basic-quiz.before.json';
import Paper from '../src/components/BasicQuizPaper.vue';
import { readBasicQuiz, type ReadyQuiz } from '../src/api/basicQuiz';
import { workspaceRouter } from './helpers/workspace-router';

const fixture = contract.find(item => item.method === 'GET' && item.path === '/api/courses/stack/basic-quiz'
  && 'state' in item.response && item.response.state === 'ready' && item.response.draft?.revision === 0)!.response;
const learner = (id = 'studentA') => Response.json({ user: { id, is_guest: false }, csrf_token: 'fixture' });
const receipt = (init: RequestInit) => {
  const sent = JSON.parse(String(init.body));
  return Response.json({ revision: sent.revision + 1, focus: sent.focus, answers: sent.answers });
};
async function quiz(): Promise<ReadyQuiz> {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(fixture)));
  const value = await readBasicQuiz('stack', new AbortController().signal);
  if (value.state !== 'ready') throw Error('Expected ready fixture');
  return value;
}
const pending = (): { promise: Promise<Response>; resolve: (response: Response) => void } => {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>(accept => { resolve = accept; });
  return { promise, resolve };
};

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it('waits for a serial save before leaving and sends only the newest unsaved edit next', async () => {
  const value = await quiz();
  const response = pending();
  const first = vi.fn((_init: RequestInit) => response.promise);
  const second = vi.fn(receipt);
  let writes = 0;
  const fetch = vi.fn(async (url: string, init: RequestInit) => url.endsWith('/session')
    ? learner() : (writes++ === 0 ? first(init) : second(init)));
  vi.stubGlobal('fetch', fetch);
  const router = await workspaceRouter('/courses/stack/practice');
  const w = mount(Paper, { props: { course: 'stack', owner: 'studentA', quiz: value }, global: { plugins: [router] } });
  await w.get('textarea').setValue('第一版');
  const leaving = router.push('/courses/stack/reading');
  await vi.waitFor(() => expect(first).toHaveBeenCalledOnce());
  await w.get('textarea').setValue('最后一版');
  expect(router.currentRoute.value.path).toContain('/practice');
  expect(w.text()).not.toContain('已自动保存');
  response.resolve(receipt(first.mock.calls[0]![0]));
  await leaving;
  expect(second).toHaveBeenCalledOnce();
  const sent = second.mock.calls[0]![0];
  expect(JSON.parse(String(sent.body))).toMatchObject({ revision: 1, answers: [{ value: '最后一版' }] });
  expect(router.currentRoute.value.path).toContain('/reading');
  expect(w.text()).toContain('已自动保存');
  w.unmount();
});

it('retains edits on a network failure and retries with the same body and idempotency key', async () => {
  const value = await quiz();
  const calls: RequestInit[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/session')) return learner();
    calls.push(init);
    if (calls.length === 1) throw new TypeError('offline');
    return receipt(init);
  }));
  const w = mount(Paper, { props: { course: 'stack', owner: 'studentA', quiz: value } });
  await w.get('textarea').setValue('断线前输入');
  await vi.waitFor(() => expect(w.text()).toContain('暂时未能保存'));
  expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('断线前输入');
  await w.findAll('button').find(button => button.text() === '重试保存')!.trigger('click');
  await flushPromises();
  expect(calls).toHaveLength(2);
  expect(calls[0]?.headers).toEqual(calls[1]?.headers);
  expect(calls[0]?.body).toBe(calls[1]?.body);
  expect(w.text()).toContain('已自动保存');
  w.unmount();
});

it('shows both conflict choices after reading the current revision, without auto-overwriting it', async () => {
  const value = await quiz();
  const answer = value.questions.at(-1)!;
  const current = { ...fixture, draft: { revision: 2, focus: answer.id,
    answers: [{ question_id: answer.id, version: answer.version, value: '服务器上的答案' }] } };
  let writes = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/session')) return learner();
    if (init.method === 'PUT') {
      writes++;
      return Response.json({ code: 'DRAFT_CONFLICT' }, { status: 409 });
    }
    return Response.json(current);
  }));
  const w = mount(Paper, { props: { course: 'stack', owner: 'studentA', quiz: value } });
  await w.get('textarea').setValue('本页答案');
  await vi.waitFor(() => expect(w.text()).toContain('其他标签页已更新草稿'));
  expect(writes).toBe(1);
  await w.findAll('button').find(button => button.text() === '使用服务器草稿')!.trigger('click');
  expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('服务器上的答案');
  expect(writes).toBe(1);
  w.unmount();
});

it('stops a queued write after the active identity changes', async () => {
  const value = await quiz();
  const fetch = vi.fn(async () => learner('studentB'));
  vi.stubGlobal('fetch', fetch);
  const w = mount(Paper, { props: { course: 'stack', owner: 'studentA', quiz: value } });
  await w.get('textarea').setValue('旧用户作答');
  await vi.waitFor(() => expect(w.emitted('invalid')).toEqual([['forbidden']]));
  expect(fetch).toHaveBeenCalledOnce();
  w.unmount();
});
