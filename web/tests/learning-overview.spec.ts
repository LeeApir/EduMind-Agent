import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/learning-activity.examples.json';
import LearningAnalysis from '../src/components/LearningAnalysis.vue';
import LearningOverview from '../src/components/LearningOverview.vue';

const baseline = examples.api_examples.overview_response;
const zone = 'Asia/Shanghai';
const props = { owner: 'learner-01', timeZone: zone };

function sample(range: string, count = 12) {
  return {
    ...baseline, range, totals: { ...baseline.totals, completed_exercises: count },
    courses: baseline.courses.map(course => ({
      ...course, course_version: 'v1', latest_position: null,
    })),
  };
}
function requested(url: string) {
  return new URL(url, 'https://local.test').searchParams.get('range')!;
}
afterEach(() => vi.unstubAllGlobals());

it('reads all ranges while retaining the current distribution and the other tab', async () => {
  const fetch = vi.fn(async (url: string) => {
    const period = requested(url);
    return Response.json(sample(period, ({ '7': 12, '30': 13, '90': 13, all: 14 })[period]));
  });
  vi.stubGlobal('fetch', fetch);
  const shell = mount(LearningAnalysis, {
    props: { ...props, historyAvailable: true },
    slots: { history: '<label>记录筛选 <input value="banker"></label>' },
    attachTo: document.body,
  });
  try {
    await flushPromises();
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/learning-analysis/overview?range=7&time_zone=' + encodeURIComponent(zone));
    const page = shell.getComponent(LearningOverview);
    expect(page.findAll('.mastery-legend li').map(item => item.text())).toEqual([
      '熟练掌握0', '基本掌握1', '初步掌握1', '尚未掌握0', '待评估3',
    ]);
    expect(page.findAll('.mastery-ring')).toHaveLength(5);
    expect(page.findAll('.mastery-strip span')).toHaveLength(10);
    for (const [period, total] of [['30', 13], ['90', 13], ['all', 14]] as const) {
      await shell.get('.analysis-toolbar-filter select').setValue(period);
      await flushPromises();
      expect(requested(fetch.mock.lastCall![0])).toBe(period);
      expect(page.get('.metrics').text()).toContain(total + ' 道');
      expect(page.get('.mastery-total').text()).toBe('知识点总数5');
    }
    expect(shell.text()).not.toContain('学习画像');
    await shell.findAll('nav button')[1]!.trigger('click');
    expect(shell.emitted('navigate')?.at(-1)).toEqual(['history']);
    await shell.setProps({ view: 'history' });
    expect(shell.get('input').element.value).toBe('banker');
    await shell.setProps({ view: 'overview' });
    expect(shell.get('.analysis-toolbar-filter select').element.value).toBe('all');
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(5);
    expect(requested(fetch.mock.lastCall![0])).toBe('all');
    await shell.setProps({ active: false });
    fetch.mockResolvedValueOnce(Response.json(sample('all', 15)));
    await shell.setProps({ active: true });
    await flushPromises();
    expect(requested(fetch.mock.lastCall![0])).toBe('all');
    expect(page.get('.metrics').text()).toContain('15 道');
  } finally {
    shell.unmount();
  }
});

it('shows a full course breakdown on hover and with chart keyboard navigation', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(sample('7'))));
  const page = mount(LearningOverview, { props, attachTo: document.body });
  try {
    await flushPromises();
    const summary = page.get('.detail-summary');
    expect(summary.text()).toContain('栈 4 道');
    expect(summary.text()).toContain('银行家算法 8 道');
    await page.get('.trend-detail').trigger('mouseenter');
    expect(page.get('[role=tooltip]').text()).toContain('银行家算法8 道');
    await page.get('.trend-detail').trigger('mouseleave');
    expect(page.find('[role=tooltip]').exists()).toBe(false);
    const selected = page.get('.trend-day[tabindex="0"]');
    selected.element.focus();
    await flushPromises();
    expect(page.get('[role=tooltip]').text()).toContain('共 12 道');
    await selected.trigger('keydown', { key: 'ArrowLeft' });
    expect(document.activeElement?.getAttribute('aria-label')).toMatch(/12-26.*无练习/);
    await page.get('.trend-day[tabindex="0"]').trigger('keydown', { key: 'Escape' });
    expect(page.find('[role=tooltip]').exists()).toBe(false);
  } finally {
    page.unmount();
  }
});

it('keeps the latest range response and clears data across account loss', async () => {
  let oldRange!: (reply: Response) => void;
  let oldOwner!: (reply: Response) => void;
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample('7')))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { oldRange = resolve; }))
    .mockResolvedValueOnce(Response.json(sample('90', 42)))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { oldOwner = resolve; }))
    .mockResolvedValueOnce(Response.json({}, { status: 403 }));
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningOverview, { props });
  await flushPromises();
  await page.get('select').setValue('30');
  await page.get('select').setValue('90');
  await flushPromises();
  oldRange(Response.json(sample('30', 999)));
  await flushPromises();
  expect(page.get('.metrics').text()).toContain('42 道');
  expect(fetch.mock.calls[1]?.[1].signal.aborted).toBe(true);
  await page.get('select').setValue('all');
  await page.setProps({ owner: 'other' });
  await flushPromises();
  oldOwner(Response.json(sample('all', 999)));
  await flushPromises();
  expect(page.get('[role=alert]').text()).toContain('无法访问学习概览');
  expect(page.find('.metrics').exists()).toBe(false);
  expect(page.find('select').exists()).toBe(false);
  page.unmount();
});

it('shows read failures, retries, and preserves zero activity and no-position states', async () => {
  const empty = {
    ...sample('7', 0),
    totals: { study_days: 0, active_courses: 0, completed_exercises: 0, reviewed_mistakes: 0 },
    days: baseline.days.map(day => ({ day: day.day, by_course: {}, total: 0 })),
    current: { ...baseline.current, distribution: null },
    courses: [],
  };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({}, { status: 503 }))
    .mockResolvedValueOnce(Response.json(empty));
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningOverview, { props });
  await flushPromises();
  expect(page.get('[role=alert]').text()).toContain('学习概览读取失败');
  await page.get('[role=alert] button').trigger('click');
  await flushPromises();
  expect(page.findAll('.trend-day')).toHaveLength(7);
  expect(page.get('.metrics').text()).toContain('0 道');
  expect(page.get('.overview-courses').text()).toContain('暂无可查看的课程学习记录');
  expect(page.text()).toContain('暂无可评估的知识点');
  page.unmount();
});

it('dispatches distinct intents for private analysis and reauthorized shared resume', async () => {
  const example = sample('7');
  const position = {
    locator: { kind: 'handout', anchor: 'stack' }, course_version: 'v1',
    accepted_at: '2026-12-27T16:04:00Z',
  };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    ...example,
    courses: [example.courses[0], {
      ...example.courses[1], title: '正式共享课', action: 'resume', distribution: null, latest_position: position,
    }],
  })));
  const page = mount(LearningOverview, { props });
  await flushPromises();
  for (const button of page.findAll('.course-action')) await button.trigger('click');
  expect(page.emitted('course')).toEqual([
    [{ action: 'analysis', courseId: 'stack' }],
    [{ action: 'resume', courseId: 'banker', position }],
  ]);
  page.unmount();
});

it('returns keyboard focus only when the original course survives the latest overview read', async () => {
  let complete!: (reply: Response) => void;
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample('7')))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { complete = resolve; }))
    .mockResolvedValueOnce(Response.json({
      ...sample('7'),
      courses: sample('7').courses.filter(course => course.course_id !== 'stack'),
    }));
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningOverview, { props, attachTo: document.body });
  const fallback = document.createElement('h1');
  fallback.tabIndex = -1;
  document.body.append(fallback);
  try {
    await flushPromises();
    const action = () => page.get('[data-course-action=stack]');
    action().element.focus();
    await action().trigger('click');
    await page.setProps({ active: false });
    fallback.focus();
    await page.setProps({ active: true });
    expect(document.activeElement).toBe(fallback);
    complete(Response.json(sample('7')));
    await flushPromises();
    expect(document.activeElement).toBe(action().element);

    await action().trigger('click');
    await page.setProps({ active: false });
    fallback.focus();
    await page.setProps({ active: true });
    await flushPromises();
    expect(page.find('[data-course-action=stack]').exists()).toBe(false);
    expect(document.activeElement).toBe(fallback);
  } finally {
    page.unmount();
    fallback.remove();
  }
});


it('hides the old snapshot on tab return and discards abandoned reads even during a failure', async () => {
  let resolveAbandoned!: (result: Response) => void;
  let resolveReturned!: (result: Response) => void;
  const empty = {
    ...sample('30', 0),
    totals: { study_days: 0, active_courses: 0, completed_exercises: 0, reviewed_mistakes: 0 },
    courses: [],
    current: { ...baseline.current, distribution: null },
    days: baseline.days.map(day => ({ ...day, total: 0, by_course: {} })),
  };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample('7')))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { resolveAbandoned = resolve; }))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { resolveReturned = resolve; }))
    .mockResolvedValueOnce(Response.json(empty));
  vi.stubGlobal('fetch', fetch);
  const shell = mount(LearningAnalysis, { props, slots: { history: '<p>学习记录内容</p>' } });
  try {
    await flushPromises();
    const overview = shell.getComponent(LearningOverview);
    expect(overview.get('.metrics').text()).toContain('12 道');
    await shell.get('select').setValue('30');
    await shell.setProps({ view: 'history' });
    expect(fetch.mock.calls[1]?.[1].signal.aborted).toBe(true);
    await shell.setProps({ view: 'overview' });
    expect(shell.get('select').element.value).toBe('30');
    expect(requested(fetch.mock.lastCall![0])).toBe('30');
    expect(overview.get('[role=status]').text()).toContain('正在读取学习概览');
    expect(overview.find('.metrics').exists()).toBe(false);
    expect(overview.find('.mastery-legend').exists()).toBe(false);
    expect(overview.find('.course-action').exists()).toBe(false);

    resolveAbandoned(Response.json(sample('30', 99)));
    await flushPromises();
    expect(overview.find('.overview-body').exists()).toBe(false);

    resolveReturned(Response.json({}, { status: 503 }));
    await flushPromises();
    expect(overview.get('[role=alert]').text()).toContain('学习概览读取失败');
    expect(overview.find('.overview-body').exists()).toBe(false);

    await overview.get('[role=alert] button').trigger('click');
    await flushPromises();
    expect(overview.get('.metrics').text()).toContain('0 道');
    expect(overview.find('.course-row').exists()).toBe(false);
    expect(requested(fetch.mock.lastCall![0])).toBe('30');
  } finally {
    shell.unmount();
  }
});
