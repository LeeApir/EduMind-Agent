import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import before from '../../docs/api/basic-quiz.before.json';
import { readBasicQuiz } from '../src/api/basicQuiz';
import after from '../../docs/api/basic-quiz.after.json';
import { workspaceRouter } from './helpers/workspace-router';
import Practice from '../src/components/GeneratedCoursePractice.vue';

function example(state: string, course = 'stack') {
  const scenario = state === 'unknown' ? 'uncertain' : 'private';
  return before.find(item => item.scenario === scenario && item.method === 'GET'
    && item.path === '/api/courses/' + course + '/basic-quiz'
    && 'state' in item.response && item.response.state === state)!.response;
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

it('projects only the question fields and consumes a varied paper as local input', async () => {
  const value = structuredClone(example('ready', 'banker'));
  if (!('questions' in value)) throw Error('Expected a ready fixture');
  Object.assign(value.questions[0]!, { reference: 'hidden reference', explanation: 'hidden explanation', topics: ['hidden topic'] });
  const fetch = vi.fn(async () => Response.json(value));
  vi.stubGlobal('fetch', fetch);
  const decoded = await readBasicQuiz('banker', new AbortController().signal);
  expect(decoded.state).toBe('ready');
  expect(JSON.stringify(decoded)).not.toContain('hidden');
  const w = mount(Practice, { props: { course: 'banker', owner: 'studentB' } });
  await flushPromises();
  expect(w.text()).toContain('共 4 道题');
  expect(w.text()).not.toContain('hidden');
  await w.get('input[type="text"]').setValue('  ');
  expect(w.get('.quiz-progress').text()).toContain('0 / 4');
  expect(w.get('progress').attributes('value')).toBe('0');
  await w.get('input[type="text"]').setValue('2');
  await w.get('input[type="checkbox"]').setValue(true);
  await w.get('input[type="radio"]').setValue(true);
  await w.get('textarea').setValue('安全序列');
  expect(w.get('.quiz-progress').text()).toContain('4 / 4');
  expect(w.get('progress').attributes('value')).toBe('4');
  expect(w.get('button.quiz-submit').text()).toBe('提交');
  expect(w.get('button.quiz-submit').attributes('disabled')).toBeUndefined();
  expect(fetch.mock.calls).toHaveLength(2);
  w.unmount();
});

it('sends the observed generation once and polls the accepted preparation state', async () => {
  vi.useFakeTimers();
  const failed = example('failed');
  const ready = example('ready');
  if (!('generation' in failed) || !('course_version' in failed)) throw Error('Expected failed state');
  const preparing = { course_id: 'stack', course_version: failed.course_version, state: 'preparing',
    stage: 'questions', generation: failed.generation + 1 };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(failed))
    .mockResolvedValueOnce(Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' }))
    .mockResolvedValueOnce(Response.json(preparing, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ ...ready, generation: preparing.generation }));
  vi.stubGlobal('fetch', fetch);
  const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
  await flushPromises();
  const retry = w.get('button.primary');
  expect(w.text()).toContain('测验生成中断，已保留进度');
  expect(retry.text()).toBe('继续生成');
  retry.element.click();
  retry.element.click();
  await w.vm.$nextTick();
  expect(retry.attributes('disabled')).toBeDefined();
  await flushPromises();
  expect(fetch.mock.calls[2]![0]).toBe('/api/courses/stack/basic-quiz/prepare');
  expect(fetch.mock.calls[2]![1].headers).toMatchObject({ 'X-CSRF-Token': 'csrf', 'Idempotency-Key': expect.any(String) });
  expect(JSON.parse(fetch.mock.calls[2]![1].body)).toEqual({
    course_id: 'stack', course_version: failed.course_version, generation: failed.generation,
  });
  expect(w.text()).toContain('正在准备试题');
  await vi.advanceTimersByTimeAsync(2500);
  await flushPromises();
  expect(w.text()).toContain('共 3 道题');
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  w.unmount();
});

it('reconciles an unknown dispatch by reading and keeps the retry action unavailable', async () => {
  const failed = example('failed');
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(failed))
    .mockResolvedValueOnce(Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' }))
    .mockResolvedValueOnce(Response.json({ code: 'UNKNOWN_DISPATCH' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(failed))
    .mockResolvedValueOnce(Response.json(example('unknown')))
    .mockResolvedValueOnce(Response.json(failed));
  vi.stubGlobal('fetch', fetch);
  const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
  await flushPromises();
  await w.get('button.primary').trigger('click');
  await flushPromises();
  expect(w.text()).toContain('上次生成结果尚待核实');
  expect(w.find('button.primary').exists()).toBe(false);
  expect(w.get('button.secondary').text()).toBe('重新读取进度');
  await w.get('button.secondary').trigger('click');
  await flushPromises();
  expect(w.find('button.primary').exists()).toBe(false);
  await w.get('button.secondary').trigger('click');
  await flushPromises();
  expect(w.get('button.primary').text()).toBe('继续生成');
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  w.unmount();
});

it.each(['DEMO_CONTINUATION_ONLY', 'NOT_READY', 'STALE_GENERATION'])(
  'shows an explicit refusal from %s and reconciles using reads only', async code => {
    const initial = example('not_started');
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json(initial))
      .mockResolvedValueOnce(Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' }))
      .mockResolvedValueOnce(Response.json({ code }, { status: 409 }))
      .mockResolvedValueOnce(Response.json(initial))
      .mockResolvedValueOnce(Response.json(example('ready')));
    vi.stubGlobal('fetch', fetch);
    const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
    await flushPromises();
    const prepare = w.get('button.primary').element;
    prepare.click();
    prepare.click();
    await flushPromises();
    expect(w.text()).toContain('当前无法准备基础测验');
    expect(w.text()).not.toMatch(/核实|DEMO_CONTINUATION_ONLY|NOT_READY|STALE_GENERATION/);
    expect(w.find('button.primary').exists()).toBe(false);
    await w.get('button.secondary').trigger('click');
    await flushPromises();
    expect(w.text()).toContain('共 3 道题');
    expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
    w.unmount();
  },
);

it('keeps a lost prepare response read-only across remounts and isolates it by account', async () => {
  const initial = example('not_started');
  let snapshot = initial;
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (init.method === 'POST') throw new TypeError('Network interrupted');
    if (url.endsWith('/session')) return Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' });
    return Response.json(snapshot);
  });
  vi.stubGlobal('fetch', fetch);
  const open = (owner = 'studentA') => mount(Practice, { props: { course: 'stack', owner } });
  const first = open();
  await flushPromises();
  await first.get('button.primary').trigger('click');
  await flushPromises();
  expect(first.text()).toContain('上次生成结果尚待核实');
  expect(first.find('button.primary').exists()).toBe(false);
  first.unmount();
  const restored = open();
  const other = open('studentB');
  await flushPromises();
  expect(restored.text()).toContain('上次生成结果尚待核实');
  expect(restored.find('button.primary').exists()).toBe(false);
  expect(other.get('button.primary').text()).toBe('准备基础测验');
  other.unmount();
  snapshot = example('failed');
  await restored.get('button.secondary').trigger('click');
  await flushPromises();
  expect(restored.get('button.primary').text()).toBe('继续生成');
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  restored.unmount();
});

it('shows an unavailable continuation without a button or internal details', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({
    ...example('failed'), retryable: false, reason: 'INTERNAL_REASON', remaining: 0,
  }));
  vi.stubGlobal('fetch', fetch);
  const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
  await flushPromises();
  expect(w.text()).toContain('基础测验当前无法继续生成');
  expect(w.text()).not.toContain('INTERNAL_REASON');
  expect(w.find('button').exists()).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(1);
  w.unmount();
});


it('does not treat an empty ready response as a paper or a retryable failure', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ ...example('ready'), questions: [], draft: {
    revision: 0, focus: null, answers: [],
  }, failure_raw: 'PRIVATE_FAILURE' }));
  vi.stubGlobal('fetch', fetch);
  const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
  await flushPromises();
  expect(w.text()).toContain('暂时无法读取基础测验');
  expect(w.text()).not.toContain('PRIVATE_FAILURE');
  expect(w.find('.quiz-submit').exists()).toBe(false);
  expect(w.find('button.primary').exists()).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(1);
  w.unmount();
});

const choiceCases = [
  { name: 'code', labels: ['S.push(x)', 'S.pop()', 'T.push(x)', 'T.pop()', 'E.peek()'] },
  { name: 'drive paths', labels: ['C:\\a.txt', 'C:a.txt', 'D:\\a.txt', 'D:a.txt', 'E:a.txt'] },
  {
    name: 'mixed list markers and semantic punctuation',
    labels: ['A. 已印字母的选项', 'B、第二项', 'C）第三项', 'D．第四项', 'E) 第五项', 'A. 保留与位置不匹配的字母', 'G: 保留冒号'],
    visible: ['已印字母的选项', '第二项', '第三项', '第四项', '第五项', 'A. 保留与位置不匹配的字母', 'G: 保留冒号'],
  },
];

it.each([
  ...choiceCases.map(choice => ({
    name: choice.name, index: 0, field: 'input[type="radio"]', kind: '单选题',
    grade: '答错', answerLabel: '正确答案', choice,
  })),
  { name: 'essay', index: 2, field: 'textarea', kind: '简答题', grade: '待自评', answerLabel: '参考答案', choice: undefined },
])('saves, submits and reopens a one-question paper for $name', async ({ index, field, kind, grade, answerLabel, choice }) => {
  const path = '/api/courses/stack/basic-quiz';
  const ready = structuredClone(example('ready'));
  const submitted = structuredClone(after.find(row => row.method === 'GET' && row.path === path
    && row.status === 200)!.response);
  if (!('questions' in ready) || !('items' in submitted) || !ready.questions || !submitted.items) {
    throw Error('Expected quiz contract samples');
  }
  const question = ready.questions[index]!;
  const item = submitted.items[index]!;
  ready.questions = [question];
  ready.draft = { revision: 0, focus: null, answers: [] };
  Object.assign(question, { failure_raw: 'PRIVATE_FAILURE', reference: 'PRIVATE_REFERENCE' });
  submitted.items = [item];
  if (choice) {
    const options = choice.labels.map((label, position) => ({ id: 'option-' + position, label }));
    Object.assign(question, { options });
    Object.assign(item, { question, response: [options[0]!.id], reference: [options[1]!.id] });
  }
  const checkOptions = (page: ReturnType<typeof mountPractice>, selector: string) => {
    if (!choice) return;
    const rows = page.findAll(selector);
    expect(rows.map(row => row.get('.quiz-option-letter').text())).toEqual(
      choice.labels.map((_, index) => String.fromCharCode(65 + index)),
    );
    expect(rows.map(row => row.get('span:last-child').text())).toEqual(choice.visible ?? choice.labels);
  };
  let completed = false;
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.endsWith('/session')) return Response.json({ user: { id: 'studentA', is_guest: false }, csrf_token: 'csrf' });
    if (init.method === 'PUT') {
      expect(url).toBe(path + '/draft');
      expect(JSON.parse(String(init.body))).toMatchObject({
        revision: 0, focus: question.question_id, answers: [{ question_id: question.question_id, value: item.response }],
      });
      return Response.json({
        revision: 1, focus: question.question_id,
        answers: [{ question_id: question.question_id, version: question.version, value: item.response }],
      });
    }
    if (init.method === 'POST') {
      expect(url).toBe(path + '/submissions');
      expect(JSON.parse(String(init.body))).toMatchObject({ revision: 1, confirm_blanks: false });
      completed = true;
    } else {
      expect([path, path + '/submissions/submission0']).toContain(url);
    }
    return Response.json(completed ? submitted : ready);
  });
  vi.stubGlobal('fetch', fetch);
  const router = await workspaceRouter('/courses/stack/practice');
  const mountPractice = () => mount(Practice, {
    props: { course: 'stack', owner: 'studentA' }, global: { plugins: [router] },
  });
  const paper = mountPractice();
  await flushPromises();
  expect(paper.text()).toContain('共 1 道题');
  expect(paper.get('.quiz-progress').text()).toContain('0 / 1');
  expect(paper.get('progress').attributes('value')).toBe('0');
  expect(paper.findAll('.quiz-index button').map(button => button.text())).toEqual(['1']);
  expect(paper.get('h1').text()).toBe('基础知识测验');
  expect(paper.findAll('h1')).toHaveLength(1);
  expect(paper.get('.quiz-number').text()).toBe('01');
  expect(paper.get('.quiz-kind-label').text()).toBe(kind);
  expect(paper.text()).not.toMatch(/PRIVATE_FAIL|PRIVATE_REFERENCE|参考答案|正确答案/);
  checkOptions(paper, '.quiz-option');
  await paper.get(field).setValue(index === 0 ? true : item.response!);
  expect(paper.get('.quiz-progress').text()).toContain('1 / 1');
  expect(paper.get('progress').attributes('value')).toBe('1');
  paper.get('button.quiz-submit').element.click();
  paper.get('button.quiz-submit').element.click();
  await flushPromises();
  expect(paper.get('[aria-label="本次测验结果"]').text()).toContain(grade + '1 题');
  expect(paper.text()).toContain(answerLabel);
  expect(paper.findAll('.quiz-feedback')).toHaveLength(1);
  checkOptions(paper, '.quiz-review-option');
  expect(paper.find('button.quiz-submit').exists()).toBe(false);
  paper.unmount();

  const review = mountPractice();
  await flushPromises();
  expect(review.text()).toContain('基础知识测验复盘');
  expect(review.text()).toContain('共 1 道题');
  await review.findAll('button').find(button => button.text() === '查看解析')!.trigger('click');
  await vi.waitFor(() => expect(review.text()).toContain(answerLabel));
  checkOptions(review, '.quiz-review-option');
  if (choice) {
    expect(review.get('.quiz-review-option input:checked').element).toBe(review.get('.quiz-review-option input').element);
    expect(review.get('.quiz-explanation .quiz-reference').text()).toBe(choice.labels[1]);
  }
  expect(review.get('.quiz-type-row h4').text()).toBe('01 · ' + kind);
  expect(review.findAll('.review-item')).toHaveLength(1);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  review.unmount();
});

it('restores recovery only from the current preparation snapshot without writing', async () => {
  const fetch = vi.fn();
  vi.stubGlobal('fetch', fetch);
  for (const flag of [true, undefined, false]) {
    fetch.mockResolvedValueOnce(Response.json({
      course_id: 'stack', course_version: 'v1', generation: 1,
      state: 'preparing', stage: 'questions', auto_recovering: flag,
    }));
    const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' } });
    await flushPromises();
    expect(w.text()).toContain('正在准备试题');
    expect(w.text().includes('自动恢复中')).toBe(flag === true);
    expect(w.find('button.primary').exists()).toBe(false);
    w.unmount();
  }
  expect(fetch.mock.calls).toHaveLength(3);
  expect(fetch.mock.calls.every(([, init]) => init.method !== 'POST')).toBe(true);
});
