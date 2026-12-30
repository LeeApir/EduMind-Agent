import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import before from '../../docs/api/basic-quiz.before.json';
import after from '../../docs/api/basic-quiz.after.json';
import Paper from '../src/components/BasicQuizPaper.vue';
import { readBasicQuiz } from '../src/api/basicQuiz';

function learner() {
  return Response.json({ user: { id: 'student', is_guest: false }, csrf_token: 'fixture' });
}

async function example(course: 'stack' | 'banker', allCorrect = false) {
  const path = '/api/courses/' + course + '/basic-quiz';
  const ready = before.find(item => item.method === 'GET' && item.path === path
    && 'state' in item.response && item.response.state === 'ready' && item.response.draft?.answers.length === 3)!.response;
  const result = after.find(item => item.method === 'POST' && item.path === path + '/submissions' && item.status === 200)!.response;
  if (!('questions' in ready) || !ready.draft || !('items' in result)) throw Error('Expected contract samples');
  const control = structuredClone(ready);
  const graded = structuredClone(result);
  if (allCorrect) {
    control.questions = control.questions!.slice(0, 2);
    control.draft!.answers = control.draft!.answers.slice(0, 2);
    graded.items = graded.items!.slice(0, 2);
    graded.items.forEach((item, index) => {
      item.result = 'correct';
      item.response = item.reference;
      control.draft!.answers[index]!.value = item.reference;
    });
  }
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(control)));
  const paper = await readBasicQuiz(course, new AbortController().signal);
  if (paper.state !== 'ready') throw Error('Expected ready');
  return { paper, ready: control, result: graded };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('sends one submission on repeated clicks and shows mixed feedback only after the successful response', async () => {
  const { paper, result } = await example('stack');
  let acknowledge!: (response: Response) => void;
  const fetch = vi.fn(async (_url: string, init: RequestInit) => init.method === 'POST'
    ? new Promise<Response>(resolve => { acknowledge = resolve; }) : learner());
  vi.stubGlobal('fetch', fetch);
  const w = mount(Paper, { props: { course: 'stack', owner: 'student', quiz: paper } });
  expect(w.find('.quiz-feedback').exists()).toBe(false);
  const submit = w.get('button.quiz-submit');
  await submit.trigger('click');
  await submit.trigger('click');
  await flushPromises();
  expect(w.find('.quiz-feedback').exists()).toBe(false);
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1);
  acknowledge(Response.json(result));
  await flushPromises();
  const buttons = w.findAll('.quiz-feedback-toggle');
  expect(buttons.map(button => button.attributes('aria-expanded'))).toEqual(['true', 'false', 'true']);
  expect(w.get('[aria-label="本次测验结果"]').text()).toContain('答错1 题');
  expect(w.findAll('.quiz-index button').map(button => button.attributes('aria-label'))).toEqual([
    '第 1 题，答错', '第 2 题，答对', '第 3 题，待自评',
  ]);
  expect(w.text()).toContain('待自评');
  expect(w.text()).toContain('参考答案');
  expect(w.text()).toContain('重要度');
  expect(w.text()).toContain('综合度');
  await buttons[1]!.trigger('click');
  expect(buttons[1]!.attributes('aria-expanded')).toBe('true');
  expect(w.find('button.quiz-submit').exists()).toBe(false);
  w.unmount();
});

it('keeps every explanation collapsed on an all-correct objective paper', async () => {
  const { paper, result } = await example('stack', true);
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => init.method === 'POST' ? Response.json(result) : learner()));
  const w = mount(Paper, { props: { course: 'stack', owner: 'student', quiz: paper } });
  await w.get('button.quiz-submit').trigger('click');
  await flushPromises();
  expect(w.findAll('.quiz-feedback-toggle').map(button => button.attributes('aria-expanded'))).toEqual(['false', 'false']);
  expect(w.findAll('.quiz-feedback--incorrect')).toHaveLength(0);
  w.unmount();
});

it('confirms blanks, reads after a lost reply, then retries using the original key and payload', async () => {
  const { paper, ready, result } = await example('banker');
  if (!HTMLDialogElement.prototype.showModal) {
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value() { this.open = true; } });
    Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value() { this.open = false; } });
  }
  const requests: RequestInit[] = [];
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.endsWith('/session')) return learner();
    if (init.method !== 'POST') return Response.json(ready);
    requests.push(init);
    if (requests.length === 1) throw new TypeError('response lost');
    return Response.json(result);
  });
  vi.stubGlobal('fetch', fetch);
  const w = mount(Paper, { props: { course: 'banker', owner: 'student', quiz: paper } });
  await w.get('button.quiz-submit').trigger('click');
  expect(w.text()).toContain('还有 1 题未答');
  expect(requests).toHaveLength(0);
  await w.get('dialog button.primary').trigger('click');
  await flushPromises();
  expect(w.find('.quiz-feedback').exists()).toBe(false);
  expect(w.text()).toContain('仍未确认提交成功');
  await w.get('button.quiz-submit').trigger('click');
  await flushPromises();
  expect(requests).toHaveLength(2);
  expect(requests[1]!.body).toBe(requests[0]!.body);
  expect(requests[1]!.headers).toEqual(requests[0]!.headers);
  expect(JSON.parse(String(requests[0]!.body))).toMatchObject({ revision: 2, confirm_blanks: true });
  expect(w.get('.quiz-feedback--blank button').attributes('aria-expanded')).toBe('true');
  expect(w.get('.quiz-index .is-blank').attributes('aria-label')).toBe('第 3 题，未答');
  expect(w.get('[aria-label="本次测验结果"]').text()).toContain('答错0 题');
  expect(w.findAll('.quiz-feedback--incorrect')).toHaveLength(0);
  w.unmount();
});

it('restores the committed result after a lost reply without posting again', async () => {
  const { paper, result } = await example('stack');
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.endsWith('/session')) return learner();
    if (init.method === 'POST') throw new TypeError('reply lost after commit');
    return Response.json(result);
  });
  vi.stubGlobal('fetch', fetch);
  const w = mount(Paper, { props: { course: 'stack', owner: 'student', quiz: paper } });
  await w.get('button.quiz-submit').trigger('click');
  await flushPromises();
  expect(w.findAll('.quiz-feedback-toggle')).toHaveLength(3);
  expect(w.find('button.quiz-submit').exists()).toBe(false);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  w.unmount();
});
