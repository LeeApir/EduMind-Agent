import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import analysisFixtures from '../../docs/api/course-analysis.examples.json';
import recommendationFixtures from '../../docs/api/course-recommendation.examples.json';
import CourseAnalysis from '../src/components/CourseAnalysis.vue';

const version = 'f'.repeat(64);
const bankerId = '00000000-0000-0000-0000-000000000101';
const stackId = '00000000-0000-0000-0000-000000000102';
const submissionId = '00000000-0000-0000-0000-000000000201';
const questionId = 'banker-trial-q2';
const stackAttempt = '00000000-0000-0000-0000-000000000202';
const bankerRef = { course_id: bankerId, course_version: version, source: 'basic_quiz',
  attempt_id: submissionId + ':' + questionId };
const stackRef = { ...bankerRef, course_id: stackId, source: 'personalized', attempt_id: stackAttempt };
const bankerCase = recommendationFixtures.advice_cases.find(test => test.id === 'single-wrong-final-answer')!;
const stackCase = recommendationFixtures.advice_cases.find(test => test.id === 'no-mistakes-in-observed-scope')!;
const label = '查看这道原题及解析。';

function report(course: string) {
  const sample = course === bankerId ? analysisFixtures.cases.banker : analysisFixtures.cases.stack;
  return { ...Object.values(sample.responses)[0], course_id: course, course_version: version };
}

function recommendation(course: string, basis = 'verified_facts') {
  const fixture = course === bankerId ? bankerCase : stackCase;
  const ref = course === bankerId ? bankerRef : stackRef;
  return Response.json({ course_id: course, course_version: version, extensions: [],
    advice: { basis, evaluation_id: basis === 'reviewed_evaluation' ? 'reviewed' : null,
      summary: fixture.copy, next_step: { kind: fixture.expected.action, label }, refs: [ref] },
  });
}

function source(course: string) {
  const isBanker = course === bankerId;
  const question = isBanker ? {
    question_id: questionId, version: 1, kind: 'single', prompt: '试分配后能否立即批准？',
    options: [{ id: 'a', label: '立即批准' }, { id: 'b', label: '还需检查安全性' }],
  } : { question_id: 'stack-q1', version: 1, kind: 'fill', prompt: 'A、B 依次入栈，谁先出栈？' };
  const sample = analysisFixtures.lookups.find(row => row.request.includes('attempts/variant/banker-a5'))!.response;
  const result = isBanker ? 'incorrect' : 'correct';
  return Response.json({
    ...sample, ref: isBanker ? bankerRef : stackRef, question, question_id: question.question_id, question_version: 1,
    position: isBanker ? 2 : 1, role: 'counted', counted_target_ids: [], result,
    feedback: { ...('feedback' in sample ? sample.feedback : {}), question, result, response: isBanker ? ['a'] : 'B',
      reference: isBanker ? ['b'] : 'B', explanation: isBanker ? '试分配后检查安全性。' : '后进先出。' },
  });
}

function setup(reply: (course: string) => Promise<Response>, evaluation?: () => string) {
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    const course = url.split('/')[3]!;
    if (url.includes('/recommendations')) return reply(course);
    if (url.endsWith('/learning-profile')) {
      return Response.json({ course_id: course, course_version: version,
        evaluation: { state: evaluation?.() } });
    }
    if (url.includes('/attempts/')) return source(course);
    if (url.endsWith('/quizzes')) return Response.json({ course_id: course,
      course_version: version, page: { next_cursor: null }, items: [],
    });
    return Response.json(report(course));
  });
  vi.stubGlobal('fetch', fetch);
  return fetch;
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
afterEach(() => vi.unstubAllGlobals());

it('places the single wrong answer between distribution and topics and opens the exact original', async () => {
  const fetch = setup(async course => recommendation(course), () => 'generating');
  const wrapper = mount(CourseAnalysis, { props: { owner: 'learner-01', course: bankerId }, attachTo: document.body });
  try {
    await flushPromises();
    const section = wrapper.get('.course-advice');
    expect(section.element.previousElementSibling?.classList).toContain('distribution');
    expect(section.element.nextElementSibling?.classList).toContain('knowledge');
    expect(section.text()).toContain(bankerCase.copy);
    expect(section.text()).toContain('AI 评价正在生成');
    expect(section.get('h2').text()).toBe('复习建议');
    expect(section.text()).not.toMatch(/反复|漏做/);
    expect(section.findAll('.advice-action')).toHaveLength(1);
    expect(section.findAll('ul button').map(item => item.text())).toEqual(['查看原题 · 基础测验第 02 题 ›']);
    const link = section.get('.advice-original');
    link.element.focus();
    await link.trigger('click');
    await flushPromises();
    expect(wrapper.get('dialog h3').text()).toBe('第 02 题 · 试分配后能否立即批准？');
    expect(wrapper.get('dialog dl').text()).toContain('还需检查安全性');
    await wrapper.get('dialog').trigger('cancel');
    await flushPromises();
    expect(document.activeElement).toBe(link.element);
    expect(fetch.mock.calls.filter(([url]) => url.includes(encodeURIComponent(bankerRef.attempt_id)))).toHaveLength(2);
    expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true);
  } finally {
    wrapper.unmount();
  }
});

it('discards an abandoned advice request, keeps verified and AI results separate and handles no evidence', async () => {
  let release!: (value: Response) => void;
  let missing = false;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const fetch = setup(async course => {
    if (course === bankerId) return pending;
    if (!missing) return recommendation(course, 'reviewed_evaluation');
    return Response.json({ course_id: course, course_version: version, advice: {
      basis: 'verified_facts', evaluation_id: null, summary: '待评估。尚无可核实作答。',
      next_step: null, refs: [],
    }, extensions: [] });
  });
  const wrapper = mount(CourseAnalysis, { props: { owner: 'learner-01', course: bankerId } });
  try {
    await flushPromises();
    expect(wrapper.get('.course-advice').text()).toContain('正在读取');
    expect(wrapper.find('.distribution').exists()).toBe(true);
    await wrapper.setProps({ course: stackId });
    await flushPromises();
    release(recommendation(bankerId));
    await flushPromises();
    expect(fetch.mock.calls.find(([url]) => url.includes(bankerId + '/analysis/recommendations'))?.[1]?.signal?.aborted).toBe(true);
    expect(wrapper.get('.course-advice h2').text()).toBe('AI 学习建议');
    expect(wrapper.get('.course-advice').text()).toContain(stackCase.copy);
    expect(wrapper.get('.course-advice').text()).not.toContain('立即批准');
    expect(wrapper.get('.advice-original').text()).toContain('个性化练习第 01 题');
    missing = true;
    await wrapper.setProps({ owner: 'learner-02' });
    await flushPromises();
    expect(wrapper.get('.course-advice').text()).toContain('待评估');
    expect(wrapper.find('.advice-action').exists()).toBe(false);
    expect(wrapper.find('.advice-original').exists()).toBe(false);
  } finally {
    wrapper.unmount();
  }
});

it('isolates advice failure, retries only advice and hides unverified references', async () => {
  let state = 'failed';
  const fetch = setup(async course => {
    if (state === 'failed') return Response.json({}, { status: 503 });
    if (state === 'mismatched') {
      const response = await recommendation(course).json();
      response.advice.refs = [bankerRef];
      return Response.json(response);
    }
    return recommendation(course);
  }, () => 'failed');
  const wrapper = mount(CourseAnalysis, { props: { owner: 'learner-01', course: stackId } });
  try {
    await flushPromises();
    expect(wrapper.get('.course-advice').text()).toContain('本课建议暂不可用');
    expect(wrapper.get('.knowledge').text()).toContain('栈顶下标');
    expect(wrapper.get('.results').text()).toContain('测验记录');
    state = 'mismatched';
    await wrapper.get('.course-advice button').trigger('click');
    await flushPromises();
    expect(wrapper.find('.advice-summary').exists()).toBe(false);
    expect(wrapper.find('.advice-original').exists()).toBe(false);
    state = 'ready';
    await wrapper.get('.course-advice button').trigger('click');
    await flushPromises();
    expect(wrapper.get('.course-advice').text()).toContain(stackCase.copy);
    expect(wrapper.get('.course-advice').text()).toContain('AI 评价暂不可用');
    expect(fetch.mock.calls.filter(([url]) => url.endsWith('/analysis'))).toHaveLength(1);
    expect(fetch.mock.calls.filter(([url]) => url.includes('/attempts/'))).toHaveLength(1);
  } finally {
    wrapper.unmount();
  }
});
