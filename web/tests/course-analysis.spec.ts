import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/course-analysis.examples.json';
import CourseAnalysis from '../src/components/CourseAnalysis.vue';

function fixture(course: 'banker' | 'stack') {
  const [summary, , history] = Object.values(examples.cases[course].responses);
  return {
    summary: { ...summary, course_version: 'v1' },
    history: {
      ...history, course_version: 'v1',
      items: history.items.map(item => ({ ...item, course_version: 'v1' })),
    },
  };
}

const stack = fixture('stack');
const banker = fixture('banker');
const props = { course: 'stack', owner: 'learner-01' };

afterEach(() => vi.unstubAllGlobals());

it('uses one count for both graphics and keeps quiz scores separate from mastery', async () => {
  const fetch = vi.fn(async (url: string) => {
    const data = url.includes('/stack/') ? stack : banker;
    return Response.json(url.endsWith('/quizzes') ? data.history : data.summary);
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(CourseAnalysis, { props, attachTo: document.body });
  await flushPromises();
  expect(page.get('.total').text()).toBe('本课知识点2');
  expect(page.findAll('.bars li').map(row => row.text())).toEqual([
    '熟练掌握0 个', '基本掌握1 个', '初步掌握0 个', '尚未掌握0 个', '待评估1 个',
  ]);
  expect(page.findAll('.ring')).toHaveLength(5);
  expect(page.findAll('.arc')).toHaveLength(2);
  for (const row of page.findAll('.bars li')) {
    const level = row.classes()[0]!;
    expect(row.attributes('style')).toBe(page.get('.ring.' + level).attributes('style'));
  }
  expect(page.get('.knowledge').text()).toContain('已评 1/2');
  expect(page.get('.knowledge').text()).toContain('建议复习');
  expect(page.get('.distribution').text()).not.toContain('%');
  await page.setProps({ course: 'banker' });
  await flushPromises();
  expect(page.text()).not.toContain('栈顶下标');
  expect(page.get('.knowledge').text()).toContain('安全性算法');
  expect(page.get('.ring.not_mastered').find('.arc').exists()).toBe(true);
  expect(page.text()).toContain('正确率 50%（1/2）');
  expect(page.text()).toContain('未答 1 · 待自评 1');
  expect(page.text()).toContain('无客观作答');
  const summaries = page.findAll('summary');
  expect(summaries.map(item => item.text())).toEqual(['题型表现', '测验记录']);
  for (const summary of summaries) {
    summary.element.focus();
    expect(document.activeElement).toBe(summary.element);
    await summary.trigger('click');
    expect(summary.element.parentElement?.open).toBe(true);
  }
  page.unmount();
});

it('discards late summaries and history after switching course or account', async () => {
  let resolveSummary!: (reply: Response) => void;
  let resolveHistory!: (reply: Response) => void;
  const first = new Promise<Response>(resolve => { resolveSummary = resolve; });
  const second = new Promise<Response>(resolve => { resolveHistory = resolve; });
  vi.stubGlobal('fetch', vi.fn()
    .mockReturnValueOnce(first)
    .mockResolvedValueOnce(Response.json(banker.summary))
    .mockReturnValueOnce(second)
    .mockResolvedValueOnce(Response.json(stack.summary))
    .mockResolvedValueOnce(Response.json(stack.history)));
  const page = mount(CourseAnalysis, { props });
  await page.setProps({ course: 'banker' });
  await flushPromises();
  resolveSummary(Response.json(stack.summary));
  await flushPromises();
  expect(page.text()).toContain('安全性算法');
  await page.setProps({ owner: 'learner-02', course: 'stack' });
  await flushPromises();
  resolveHistory(Response.json(banker.history));
  await flushPromises();
  expect(page.text()).toContain('栈顶下标');
  expect(page.text()).not.toContain('正确率 50%');
  await page.setProps({ owner: '' });
  expect(page.text()).not.toContain('栈顶下标');
  expect(page.text()).toContain('无法访问本课分析');
  page.unmount();
});

it('distinguishes preparation, empty topics, no submissions, unassessed and failed reads', async () => {
  const blank = { ...stack.summary, quiz_stats_state: 'no_submission',
    question_types: stack.summary.question_types.map(t => ({ ...t, counts: stack.summary.question_types[0]!.counts })) };
  const noHistory = { ...stack.history, items: [] };
  const preparing = { ...blank, topics: [], topics_state: 'preparing', coverage: null, distribution: null };
  const empty = { ...preparing, topics_state: 'empty', coverage: { assessed_target_count: 0, target_count: 0 },
    distribution: { ...stack.summary.distribution, total: 0, basic: 0, unassessed: 0 } };
  const unassessed = { ...blank, topics: [stack.summary.topics[1]],
    coverage: { assessed_target_count: 0, target_count: 1 },
    distribution: { ...stack.summary.distribution, total: 1, basic: 0 } };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(preparing)).mockResolvedValueOnce(Response.json(noHistory))
    .mockResolvedValueOnce(Response.json(empty)).mockResolvedValueOnce(Response.json(noHistory))
    .mockResolvedValueOnce(Response.json(unassessed)).mockResolvedValueOnce(Response.json(noHistory))
    .mockResolvedValueOnce(Response.json({ code: 'UNAVAILABLE' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json(stack.summary)).mockResolvedValueOnce(Response.json({}, { status: 404 }));
  vi.stubGlobal('fetch', fetch);
  const page = mount(CourseAnalysis, { props });
  await flushPromises();
  expect(page.text()).toContain('正在准备知识点清单');
  expect(page.text()).toContain('暂无测验记录');
  await page.setProps({ owner: 'second' });
  await flushPromises();
  expect(page.text()).toContain('暂无可评估的知识点');
  expect(page.find('.chart').exists()).toBe(false);
  await page.setProps({ owner: 'third' });
  await flushPromises();
  expect(page.get('.unassessed').text()).toContain('待评估1 个');
  expect(page.get('.ring.unassessed').attributes('style')).toContain('--fraction: 1');
  await page.setProps({ owner: 'fourth' });
  await flushPromises();
  expect(page.text()).toContain('学习分析读取失败');
  await page.get('button').trigger('click');
  await flushPromises();
  expect(page.text()).toContain('无法访问本课分析');
  expect(page.text()).not.toContain('栈顶下标');
  page.unmount();
});


it('retries only the history page and preserves the current version summary', async () => {
  const old = { ...stack.history.items[0], submission_id: 'old', course_version: 'v0',
    version_state: 'historical', detail_state: 'summary_only', counts: null };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(stack.summary))
    .mockResolvedValueOnce(Response.json({ ...stack.history, page: { next_cursor: 'next=' } }))
    .mockResolvedValueOnce(Response.json({}, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ ...stack.history, items: [old] }));
  vi.stubGlobal('fetch', fetch);
  const page = mount(CourseAnalysis, { props });
  await flushPromises();
  await page.get('.results > details:last-child > button').trigger('click');
  await flushPromises();
  expect(page.text()).toContain('测验记录读取失败');
  expect(page.text()).toContain('栈顶下标');
  await page.get('.results > details:last-child > button').trigger('click');
  await flushPromises();
  expect(fetch.mock.calls[3]![0]).toBe('/api/courses/stack/analysis/quizzes?cursor=next%3D');
  expect(page.text()).toContain('历史版本');
  expect(page.text()).toContain('题目明细不可用');
  expect(page.findAll('time')).toHaveLength(2);
  expect(page.find('.results > details:last-child > button').exists()).toBe(false);
  page.unmount();
});
