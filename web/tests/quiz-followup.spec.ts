import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { ref } from 'vue';
import examples from '../../docs/api/quiz-followup.examples.json';
import after from '../../docs/api/basic-quiz.after.json';
import { readQuizReview } from '../src/api/basicQuiz';
import { mistakeVariantSource, quizFollowupContext, requestFollowup } from '../src/api/quizFollowup';
import type { MistakeEntry } from '../src/api/mistakes';
import QuizReview from '../src/components/QuizReview.vue';
import QuizFollowupPanel from '../src/components/QuizFollowupPanel.vue';
import QuizFollowupVariant from '../src/components/QuizFollowupVariant.vue';

const base = '/api/courses/stack/basic-quiz/submissions/submission0/items/q0_1/';
const history = examples.find(row => row.path === '/api/mistakes/submission0/q0_1/original' && row.status === 200)!;
const entry = (history.response as {entry: MistakeEntry}).entry;
const source = mistakeVariantSource(entry)!;
const ready = examples.find(row => row.path === base + 'variant' && row.response.state === 'ready')!.response;
const submitted = examples.find(row => row.path === base + 'variant' && row.response.state === 'submitted')!.response;
const session = () => Response.json({ user: {id: 'studentA', is_guest: false}, csrf_token: 'csrf' });
const idle = () => Response.json({state: 'idle', generation: 0});
const running = (generation: number) => Response.json({state: 'running', generation}, {status: 202});
const click = async (wrapper: VueWrapper, name: string) => {
  await wrapper.findAll('button').find(button => button.text() === name)!.trigger('click');
  await flushPromises();
};
enableAutoUnmount(afterEach);
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function setup() {
  const identity = ref({owner: 'studentA', guest: false});
  const login = vi.fn();
  const invalid = vi.fn();
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  const global = {provide: {[quizFollowupContext]: {
    identity: () => identity.value, course: () => 'stack', login, invalid,
  }}};
  return {identity, login, invalid, fetch, global};
}

async function review(course: string, global: ReturnType<typeof setup>['global']) {
  const row = after.find(item => item.method === 'GET' && item.path === '/api/courses/' + course + '/basic-quiz')!;
  vi.mocked(fetch).mockResolvedValueOnce(Response.json(row.response));
  if (course === 'stack') vi.mocked(fetch).mockImplementationOnce(idle);
  const data = await readQuizReview(course, course === 'stack' ? 'submission0' : 'submission1', new AbortController().signal);
  return mount(QuizReview, {props: {course, review: data, question: data.items[0]!.question.id},
    global, attachTo: document.body, slots: {bookmark: '收藏入口'}});
}

it('keeps the explanation beside the kind when collapsed and only asks guests to sign in', async () => {
  const {identity, login, fetch, global} = setup();
  identity.value.guest = true;
  const w = await review('banker', global);
  expect(w.findAll('.quiz-type-row button')).toHaveLength(4);
  expect(w.get('.quiz-feedback--blank button').attributes('disabled')).toBeDefined();
  expect(w.text()).toContain('暂无本人答案');
  expect(w.find('.quiz-feedback--correct .quiz-explanation').isVisible()).toBe(true);
  await w.get('.quiz-feedback-toggle').trigger('click');
  expect(w.get('.quiz-feedback--correct .quiz-explanation').isVisible()).toBe(false);
  await click(w, 'AI 讲解');
  expect(login).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  identity.value = {owner: 'studentB', guest: false};
  await flushPromises();
  expect(w.text()).toContain('收藏入口');
  expect(fetch).toHaveBeenCalledTimes(1);
});

it('polls only while running, resumes after an explicit retry and ignores a late previous account', async () => {
  const {identity, fetch, global} = setup();
  vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
  const w = await review('stack', global);
  await flushPromises();
  fetch.mockImplementationOnce(idle).mockImplementationOnce(session).mockReturnValueOnce(running(1))
    .mockResolvedValueOnce(Response.json({state: 'failed', generation: 1, reason: 'review', retryable: true}));
  await click(w, 'AI 讲解');
  expect(w.text()).toContain('正在准备');
  await vi.advanceTimersByTimeAsync(1200);
  expect(w.text()).toContain('继续生成');
  fetch.mockImplementationOnce(session).mockReturnValueOnce(running(2))
    .mockResolvedValueOnce(Response.json({state: 'unknown', generation: 2}));
  await click(w, '继续生成');
  await vi.advanceTimersByTimeAsync(1200);
  expect(w.text()).toContain('尚待核实');
  const count = fetch.mock.calls.length;
  await vi.advanceTimersByTimeAsync(6000);
  expect(fetch).toHaveBeenCalledTimes(count);
  let finish!: (result: Response) => void;
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await click(w, '重新查看状态');
  identity.value = {owner: 'studentB', guest: false};
  fetch.mockImplementationOnce(idle);
  finish(Response.json({state: 'ready', generation: 2, text: '旧账号讲解'}));
  await flushPromises();
  expect(w.text()).not.toContain('旧账号讲解');
  expect(w.find('.followup-panel').exists()).toBe(false);
});

it('recovers the same submitted variant through the mistake entry after a lost response', async () => {
  const {fetch, global} = setup();
  const w = await review('stack', global);
  await flushPromises();
  fetch.mockImplementationOnce(idle).mockImplementationOnce(session).mockReturnValueOnce(running(1))
    .mockResolvedValueOnce(Response.json(ready)).mockResolvedValueOnce(Response.json(ready));
  await click(w, '再练一题');
  expect(w.get('.quiz-feedback-toggle').attributes('aria-expanded')).toBe('true');
  await click(w, '返回原题');
  await click(w, '继续加练');
  expect(w.get('dialog').text()).not.toContain('正确答案');
  await w.get('dialog input').setValue(true);
  fetch.mockImplementationOnce(session).mockRejectedValueOnce(new TypeError('lost'))
    .mockResolvedValueOnce(Response.json(submitted)).mockResolvedValueOnce(Response.json(submitted));
  await click(w, '提交这一题');
  expect(w.get('dialog').text()).toContain('正确答案');
  const call = fetch.mock.calls.find(([path]) => path === base + 'variant/answer')!;
  expect(JSON.parse(call[1].body).answer).toEqual({question_id: 'n7', version: 1, value: ['a']});
  await click(w, '返回原题');
  expect(document.activeElement?.textContent?.trim()).toBe('查看加练反馈');
  w.unmount();
  fetch.mockImplementation(() => Response.json(submitted));
  const other = mount(QuizFollowupVariant, {props: {source}, global, attachTo: document.body});
  await flushPromises();
  await click(other, '查看加练反馈');
  expect(other.text()).toContain('答错了');
  expect(fetch.mock.calls.at(-1)![0]).toBe(base + 'variant');
  expect(mistakeVariantSource({...entry, origin: 'variant'})).toBeUndefined();
});

it('rejects a leaked scoring key and clears access on revocation', async () => {
  const {fetch, global, invalid} = setup();
  fetch.mockResolvedValueOnce(Response.json({...ready, reference: ['b']}));
  await expect(requestFollowup(source, 'variant', new AbortController().signal)).rejects.toMatchObject({status: 502});
  fetch.mockResolvedValueOnce(Response.json(ready)).mockResolvedValueOnce(Response.json({}, {status: 404}));
  const w = mount(QuizFollowupVariant, {props: {source}, global, attachTo: document.body});
  await flushPromises();
  await click(w, '继续加练');
  expect(invalid).toHaveBeenCalledOnce();
  expect(w.text()).not.toContain('栈顶');
  expect(w.find('dialog').exists()).toBe(false);
});

it('reuses the exact answer and request key after an uncertain commit and drops input on account change', async () => {
  const {identity, fetch, global} = setup();
  fetch.mockResolvedValueOnce(Response.json(ready)).mockResolvedValueOnce(Response.json(ready));
  const w = mount(QuizFollowupVariant, {props: {source}, global, attachTo: document.body});
  await flushPromises();
  await click(w, '继续加练');
  await w.get('dialog input').setValue(true);
  fetch.mockImplementationOnce(session).mockRejectedValueOnce(new TypeError('lost'))
    .mockResolvedValueOnce(Response.json(ready));
  await click(w, '提交这一题');
  expect(w.get('fieldset').attributes('disabled')).toBeDefined();
  fetch.mockImplementationOnce(session).mockResolvedValueOnce(Response.json(submitted));
  await click(w, '重试提交');
  const writes = fetch.mock.calls.filter(([path]) => path.endsWith('/answer'));
  expect(writes).toHaveLength(2);
  expect(writes[0]![1].headers).toEqual(writes[1]![1].headers);
  expect(writes[0]![1].body).toEqual(writes[1]![1].body);
  fetch.mockImplementationOnce(idle);
  identity.value = {owner: 'studentB', guest: false};
  await flushPromises();
  expect(w.find('dialog').exists()).toBe(false);
  expect(w.text()).toBe('再练一题');
});

it('keeps the first variant request open on rapid clicks and only rereads a dispatch conflict', async () => {
  const {fetch, global} = setup();
  const failed = {state: 'failed', generation: 1, reason: 'generation', retryable: true};
  fetch.mockImplementationOnce(idle).mockImplementationOnce(idle).mockImplementationOnce(session)
    .mockResolvedValueOnce(Response.json({state: 'running', generation: 1, auto_recovering: true}, {status: 202}))
    .mockResolvedValueOnce(Response.json({...failed, auto_recovering: true}));
  const w = mount(QuizFollowupVariant, {props: {source}, global, attachTo: document.body});
  await flushPromises();
  vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
  const trigger = w.get('.followup-trigger button').element;
  trigger.click();
  trigger.click();
  await flushPromises();
  expect(w.get('dialog').text()).toContain('正在准备');
  expect(w.text()).toContain('自动恢复中');
  await vi.advanceTimersByTimeAsync(1200);
  expect(w.text()).toContain('继续生成');

  expect(w.text()).not.toContain('自动恢复中');
  fetch.mockImplementationOnce(session)
    .mockResolvedValueOnce(Response.json({code: 'UNKNOWN_DISPATCH', failure_raw: 'PRIVATE_FAILURE'}, {status: 409}))
    .mockResolvedValueOnce(Response.json(failed))
    .mockResolvedValueOnce(Response.json({state: 'unknown', generation: 1}))
    .mockResolvedValueOnce(Response.json(failed));
  await click(w, '继续生成');
  expect(w.text()).toContain('尚待核实');
  expect(w.text()).not.toMatch(/继续生成|UNKNOWN_DISPATCH|PRIVATE_FAILURE/);
  const count = fetch.mock.calls.length;
  await vi.advanceTimersByTimeAsync(5000);
  expect(fetch).toHaveBeenCalledTimes(count);
  await click(w, '重新查看状态');
  expect(w.text()).not.toContain('继续生成');
  await click(w, '重新查看状态');
  expect(w.text()).toContain('继续生成');
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(2);
});


it('opens an explanation from one explicit click, then reopens it read-only', async () => {
  const {fetch, global} = setup();
  const explanation = {state: 'ready', generation: 1, text: '本题的已审核讲解。'};
  const w = mount(QuizFollowupPanel, {props: {kind: 'explanation', source}, global, attachTo: document.body});
  await flushPromises();
  expect(fetch).not.toHaveBeenCalled();
  vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
  fetch.mockImplementationOnce(idle).mockImplementationOnce(session).mockReturnValueOnce(running(1))
    .mockResolvedValueOnce(Response.json(explanation));
  await click(w, 'AI 讲解');
  expect(w.text()).toContain('正在准备');
  await vi.advanceTimersByTimeAsync(1200);
  expect(w.text()).toContain(explanation.text);
  expect(w.text()).not.toContain('开始生成');
  expect(fetch.mock.calls.filter(([path, init]) => path.endsWith('/explanation') && init?.method === 'POST')).toHaveLength(1);
  const trigger = w.get('.followup-trigger button').element;
  await w.get('.followup-panel').trigger('keydown', {key: 'Escape'});
  await flushPromises();
  expect(document.activeElement).toBe(trigger);
  fetch.mockResolvedValueOnce(Response.json(explanation));
  await click(w, 'AI 讲解');
  expect(w.text()).toContain(explanation.text);
  expect(fetch.mock.calls.filter(([path, init]) => path.endsWith('/explanation') && init?.method === 'POST')).toHaveLength(1);
});

it('does not queue from an unavailable read, a manual reread or a late idle result after switching questions', async () => {
  const {fetch, global} = setup();
  const w = mount(QuizFollowupPanel, {props: {kind: 'explanation', source}, global, attachTo: document.body});
  fetch.mockResolvedValueOnce(Response.json({code: 'GENERATION_DISABLED'}, {status: 409}));
  await click(w, 'AI 讲解');
  expect(w.text()).toContain('当前无法发起生成');
  fetch.mockImplementationOnce(idle);
  await click(w, '重新读取');
  expect(w.text()).not.toContain('开始生成');
  await click(w, '收起讲解');
  let finish!: (response: Response) => void;
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await w.get('.followup-trigger button').trigger('click');
  await w.setProps({source: {...source, question_id: 'different-question'}});
  finish(idle());
  await flushPromises();
  expect(w.find('.followup-panel').exists()).toBe(false);
  expect(fetch.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
});
