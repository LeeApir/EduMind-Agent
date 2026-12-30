import { afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import after from '../../docs/api/basic-quiz.after.json';
import Practice from '../src/components/GeneratedCoursePractice.vue';
import { readQuizReview } from '../src/api/basicQuiz';
import { resolveChapter } from '../src/lessons/quizMaterials';
import { workspaceRouter } from './helpers/workspace-router';

const result = after.find(row => row.method === 'GET' && row.path === '/api/courses/stack/basic-quiz'
  && row.status === 200)!.response;
afterEach(() => vi.unstubAllGlobals());

it('reads the exact submission, returns to the original question and clears it on revocation', async () => {
  const fetch = vi.fn(async (path: string, _init?: RequestInit) => {
    if (path.endsWith('/mastery')) return Response.json({
      course_id: 'stack', course_version: result.course_version,
      topics: [{
        topic_id: 't1', name: '出栈顺序', level: 'unassessed',
        assessed_target_count: 0, target_count: 1, evidence_count: 1, review_suggested: true,
        targets: [{ target_id: '跟踪栈顶', level: 'unassessed', review_suggested: true, evidence: [] }],
      }],
    });
    if (path.endsWith('/wrong')) return Response.json({ code: 'NOT_FOUND' }, { status: 404 });
    return Response.json(result);
  });
  vi.stubGlobal('fetch', fetch);
  const router = await workspaceRouter('/courses/stack/practice');
  const w = mount(Practice, { props: { course: 'stack', owner: 'studentA' }, global: { plugins: [router] } });
  await flushPromises();
  expect(w.get('h1').text()).toBe('基础知识测验复盘');
  expect(w.text()).toContain('回顾错题');
  expect(w.find('.quiz-feedback').exists()).toBe(false);
  await w.findAll('button').find(button => button.text() === '查看原题')!.trigger('click');
  await vi.waitFor(() => expect(w.text()).toContain('答案解析'));
  expect(fetch.mock.calls.map(([path]) => path)).toContain(
    '/api/courses/stack/basic-quiz/submissions/submission0',
  );
  expect(w.text()).toContain('已评 0/1');
  expect(w.get('button.quiz-feedback-toggle').attributes('aria-expanded')).toBe('true');
  expect(w.text()).toContain('原课堂场景不可用');
  expect(w.get('h1').text()).toBe('基础知识测验');
  expect(w.get('.quiz-index .is-incorrect').attributes('aria-current')).toBe('true');
  await w.findAll('button').find(button => button.text() === '返回复盘')!.trigger('click');
  await vi.waitFor(() => expect(w.get('h1').text()).toBe('基础知识测验复盘'));
  await router.push('/courses/stack/practice?submission=wrong&question=q0_1');
  await flushPromises();
  expect(w.text()).toContain('无法访问');
  expect(w.text()).not.toContain('答案解析');
  expect(w.text()).not.toContain('本课知识点掌握度');
  expect(fetch.mock.calls.every(([, init]) => !init.method)).toBe(true);
  w.unmount();
});

it('rejects another submission even if it belongs to the same course', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(result)));
  await expect(readQuizReview('stack', 'wrong', new AbortController().signal)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
});

it('requires both the chapter and its exact classroom outline', async () => {
  const context = {
    course: 'stack', classroom: { scenes: [{ id: 'scene0', outlineId: 'a' }] },
    handout: async () => ({ status: 'ready', draft: { core: [{ outlineIds: ['b'] }, { outlineIds: ['a'] }] } }),
    open: vi.fn(), forbidden: vi.fn(),
  } as unknown as Parameters<typeof resolveChapter>[0];
  const topic = { id: 't', name: '栈', scene: 'scene0', chapter: 'ch1' };
  expect(await resolveChapter(context, topic)).toBeUndefined();
  expect(await resolveChapter(context, { ...topic, chapter: 'ch2' })).toBe(2);
  expect(await resolveChapter(context, { ...topic, chapter: 'ch3' })).toBeUndefined();
  expect(await resolveChapter(context, { ...topic, scene: 'missing', chapter: 'ch2' })).toBeUndefined();
});
