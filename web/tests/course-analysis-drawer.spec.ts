import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/course-analysis.examples.json';
import CourseAnalysis from '../src/components/CourseAnalysis.vue';

const banker = Object.values(examples.cases.banker.responses);
const stack = Object.values(examples.cases.stack.responses);
const payloads = [...banker, ...stack];
const topics = [banker[1], stack[1]];

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
afterEach(() => vi.unstubAllGlobals());

function fixture(topicOnly = false) {
  const requests: { url: string; method: string }[] = [];
  let reply: (() => Promise<Response>) | undefined;
  const read = async (url: string, options?: RequestInit) => {
    requests.push({ url, method: options?.method ?? 'GET' });
    const normalized = decodeURIComponent(url.replaceAll('v1', '1'));
    if (normalized.includes('/attempts/')) {
      if (reply) return reply();
      const aid = normalized.split('/').at(-1)?.split('?')[0];
      const alias = aid?.endsWith(':banker-analysis-q-blank') ? 'banker-analysis-blank' : aid;
      const row = examples.lookups.find(item => item.request === 'GET ' + normalized.replace(
        '/basic_quiz/' + aid, '/basic_quiz/' + alias,
      ) && item.status === 200);
      const related = topics.flatMap(data => 'attempts' in data ? data.attempts : [])
        .find(item => item.ref.attempt_id === alias);
      if (row && related) return Response.json({ ...row.response, role: related.role,
        counted_target_ids: related.counted_target_ids, ref: { ...related.ref, attempt_id: aid, course_version: 'v1' } });
    }
    const id = normalized.split('/')[3];
    const cases = id === 'banker' ? banker : stack;
    let source = cases[0];
    if (normalized.includes('/topics/')) source = cases[1];
    else if (normalized.includes('/quizzes')) source = cases[2];
    if (!source || !payloads.includes(source)) return Response.json({}, { status: 404 });
    const data = JSON.parse(JSON.stringify(source).replaceAll('"course_version":1', '"course_version":"v1"'));
    if (topicOnly && normalized.includes('/topics/')) {
      data.topic.assessed_target_count = 0;
      data.targets = data.targets.map((target: { target_id: string }) => ({
        target_id: target.target_id, level: 'unassessed', review_suggested: false,
        correct_streak: 0, error_streak: 0, correct_count: 0, evidence_count: 0,
      }));
      const counted = data.attempts.find((attempt: { role: string }) => attempt.role === 'counted');
      counted.counted_target_ids = [];
    } else if (topicOnly && data.topics) {
      const topic = data.topics.find((entry: { topic_id: string }) => entry.topic_id === 'banker-safety');
      data.coverage.assessed_target_count -= topic.assessed_target_count;
      topic.assessed_target_count = 0;
    }
    if (normalized.includes('submission_id=')) {
      for (const row of data.items) {
        for (const item of row.attempts) item.ref.attempt_id = row.submission_id + ':' + item.question_id;
      }
    }
    return Response.json(data);
  };
  vi.stubGlobal('fetch', vi.fn(read));
  return { requests, override: (handler: typeof reply) => { reply = handler; } };
}

it('distinguishes topic-level grading from an assessed learning target', async () => {
  fixture(true);
  const page = mount(CourseAnalysis, { props: { course: 'banker', owner: 'user' } });
  await flushPromises();
  expect(page.get('.knowledge').text()).toContain('按知识点定级');
  await page.get('[data-topic="banker-safety"]').trigger('click');
  await flushPromises();
  const drawer = page.get('dialog');
  expect(drawer.text()).toContain('按知识点定级');
  expect(drawer.text()).toContain('细分目标暂无独立作答依据');
  expect(drawer.text()).toContain('计入知识点等级');
  expect(drawer.text()).not.toContain('已评 0/');
  page.unmount();
});

it('reopens the exact variant and redo, returns focus and refuses a late revoked original', async () => {
  const { requests, override } = fixture();
  const page = mount(CourseAnalysis, { props: { course: 'banker', owner: 'user' }, attachTo: document.body });
  await flushPromises();
  const launch = page.get('[data-topic="banker-safety"]');
  launch.element.focus();
  await launch.trigger('click');
  await flushPromises();
  expect(page.get('dialog').text()).toContain('安全性算法');
  expect(page.get('dialog').text()).toContain('连续错答已达到分级判断条件');
  expect(page.get('dialog').text()).toContain('暂无可核实的独立作答依据');
  function row(label: string) {
    return page.findAll('.attempts li').find(item => item.text().includes(label))!.get('button');
  }
  const chosen = row('单题加练');
  await Promise.all([chosen.trigger('click'), chosen.trigger('click')]);
  await flushPromises();
  expect(page.get('dialog').text()).toContain('原题反馈');
  expect(requests.filter(r => r.url.includes('/attempts/variant/banker-a5'))).toHaveLength(1);
  expect(page.get('dialog dl').text()).toContain('我的作答');
  await page.get('dialog').trigger('cancel');
  await flushPromises();
  expect(document.activeElement).toBe(chosen.element);
  await row('解析后重做').trigger('click');
  await flushPromises();
  expect(requests.some(r => r.url.includes('/attempts/redo/banker-adjusted'))).toBe(true);
  await page.get('dialog').trigger('cancel');
  await flushPromises();
  override(async () => Response.json({ code: 'NOT_FOUND' }, { status: 404 }));
  await row('基础测验 · 第 1').trigger('click');
  await flushPromises();
  expect(page.get('[role="alert"]').text()).toContain('该题已失效');
  expect(page.find('dialog dl').exists()).toBe(false);
  await page.get('dialog').trigger('cancel');
  await flushPromises();
  expect(page.find('dialog').exists()).toBe(false);
  expect(document.activeElement).toBe(launch.element);
  expect(requests.every(r => r.method === 'GET')).toBe(true);
  page.unmount();
});

it('discards an attempt response after the drawer closes and disables missing handout links', async () => {
  const { override } = fixture();
  let release!: (value: Response) => void;
  const late = new Promise<Response>(resolve => { release = resolve; });
  override(() => late);
  const page = mount(CourseAnalysis, { props: { course: 'stack', owner: 'user' } });
  await flushPromises();
  await page.get('[data-topic="stack-order"]').trigger('click');
  await flushPromises();
  const handout = page.findAll('dialog button').find(button => button.text() === '阅读讲义')!;
  expect(handout.attributes('disabled')).toBeDefined();
  const first = page.get('.attempts button');
  await first.trigger('click');
  await page.get('dialog').trigger('cancel');
  release(Response.json({ secret: 'late-response' }));
  await flushPromises();
  expect(page.find('dialog').exists()).toBe(false);
  expect(page.text()).not.toContain('late-response');
  page.unmount();
});

it('finds the specific unanswered quiz item without exposing feedback', async () => {
  const { requests } = fixture();
  const page = mount(CourseAnalysis, { props: { course: 'banker', owner: 'user' } });
  await flushPromises();
  await page.findAll('summary')[1]!.trigger('click');
  await page.findAll('button').find(button => button.text() === '查看测验详情')!.trigger('click');
  await flushPromises();
  const blank = page.findAll('.attempts li').find(item => item.text().includes('第 3 题 · 未作答'))!;
  await blank.get('button').trigger('click');
  await flushPromises();
  expect(page.get('dialog').text()).toContain('本题未作答');
  expect(page.find('dialog dl').exists()).toBe(false);
  expect(requests.some(r => r.url.includes('banker-analysis-q-blank'))).toBe(true);
  page.unmount();
});
