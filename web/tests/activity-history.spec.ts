import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/learning-activity.examples.json';
import type { HistoryItem } from '../src/api/activityHistory';
import LearningAnalysis from '../src/components/LearningAnalysis.vue';
import LearningActivityHistory from '../src/components/LearningActivityHistory.vue';

const base = examples.api_examples.overview_response;
const owner = 'learner-01';
const timeZone = 'Asia/Shanghai';
const day = '2026-12-27';
const at = '2026-12-27T12:02:00Z';
const segment: HistoryItem = {
  activity_id: 'e18', course_id: 'banker', course_version: 'v1', title: '银行家算法',
  shared: false, type: 'classroom', local_day: day, tail_at: at, start_at: '2026-12-27T12:00:00Z',
  atomic_count: 3, completed_exercises: 0, reviewed_mistakes: 0,
  locator: { kind: 'classroom', scene: 'scene-8', scene_index: 8, scene_count: 10 },
};
const quiz: HistoryItem = {
  ...segment, activity_id: 'e12', type: 'quiz', atomic_count: 1, completed_exercises: 3,
  tail_at: '2026-12-27T02:04:00Z', start_at: '2026-12-27T02:04:00Z',
  results: { correct: 1, incorrect: 1, self: 1, blank: 1 },
  locator: { kind: 'quiz_review', submission_id: 'banker-sub', question_id: 'banker-q4' },
};
const handout: HistoryItem = {
  ...segment, activity_id: 'e21', type: 'handout', atomic_count: 1, course_id: 'stack',
  title: '栈', locator: { kind: 'handout', anchor: 'cases' },
};
const redo: HistoryItem = {
  ...quiz, activity_id: 'e13', type: 'review', completed_exercises: 1, reviewed_mistakes: 1,
  results: { incorrect: 1 },
  locator: { kind: 'mistake_history', submission_id: 'banker-sub', question_id: 'q4',
    attempt_id: 'e13', origin: 'variant', source: 'redo', version: 1 },
};
function list(items: HistoryItem[], cursor: string | null = null) {
  return Response.json({ as_of: base.as_of, time_zone: timeZone,
    days: items.length ? [{ day, items }] : [], next_cursor: cursor });
}
function overview() {
  return Response.json({
    ...base, courses: base.courses.map(course => ({ ...course, course_version: 'v1', latest_position: null })),
  });
}
function path(url: string) {
  return new URL(url, 'https://local.test');
}
afterEach(() => vi.unstubAllGlobals());

it('composes filters, defaulting to 30 days, and keeps the original records entry', async () => {
  const fetch = vi.fn(async (url: string) => {
    const { pathname, searchParams } = path(url);
    if (pathname.endsWith('/overview')) return overview();
    const values = [segment, quiz, handout].filter(item =>
      (!searchParams.has('course_id') || searchParams.get('course_id') === item.course_id)
      && (!searchParams.has('type') || searchParams.get('type') === item.type));
    return list(searchParams.get('range') === '7' ? [] : values);
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningActivityHistory, { props: { owner, timeZone } });
  await flushPromises();
  expect(fetch.mock.calls.map(([url]) => url)).toContain(
    '/api/learning-analysis/history?range=30&time_zone=' + encodeURIComponent(timeZone));
  expect(page.findAll('.activity-row')).toHaveLength(3);
  expect(page.text()).toContain('第 8/10 幕');
  expect(page.text()).toContain('答对 1 题，答错 1 题，待自评 1 题，未答 1 题');
  expect(page.get('a').attributes('href')).toBe('/history');
  const [course, activity, period] = page.findAll('select');
  await course!.setValue('banker');
  await activity!.setValue('classroom');
  await flushPromises();
  expect(page.findAll('.activity-row')).toHaveLength(1);
  await period!.setValue('7');
  await flushPromises();
  const query = path(fetch.mock.lastCall![0]).searchParams;
  expect([...query]).toEqual([['range', '7'], ['time_zone', timeZone],
    ['course_id', 'banker'], ['type', 'classroom']]);
  expect(page.text()).toContain('没有符合条件的学习记录');
  page.unmount();
});

it('passes independent exact positions and restores tab, course filter and keyboard focus', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.includes('/overview') ? overview()
    : list(path(url).searchParams.has('course_id') ? [segment, quiz, redo] : [segment, quiz, redo, handout])));
  const target = vi.fn().mockResolvedValue(true);
  const page = mount(LearningAnalysis, {
    props: { owner, timeZone, view: 'history', openHistoryTarget: target },
    attachTo: document.body,
  });
  try {
    await flushPromises();
    await page.get('select').setValue('banker');
    await flushPromises();
    const actions = page.findAll('.activity-link');
    for (const action of actions) await action.trigger('click');
    expect(target.mock.calls.map(([item]) => item.locator)).toEqual([
      segment.locator, quiz.locator, redo.locator,
    ]);
    expect(target.mock.calls[0]?.[0]).toMatchObject({ courseId: 'banker', courseVersion: 'v1', shared: false });
    actions[0]!.element.focus();
    await page.setProps({ active: false });
    await page.setProps({ active: true });
    await flushPromises();
    expect(document.activeElement).toBe(page.findAll('.activity-link')[0]!.element);
    await page.setProps({ view: 'overview' });
    await page.setProps({ view: 'history' });
    await flushPromises();
    expect(page.findAll('select').find(select => select.element.value === 'banker')).toBeDefined();
    expect(document.activeElement).toBe(page.findAll('.activity-link')[0]!.element);
    expect(page.findAll('.activity-row')).toHaveLength(3);
  } finally {
    page.unmount();
  }
});

it('appends same-day submissions and drops the old snapshot on cursor staleness', async () => {
  let count = 0;
  const fetch = vi.fn(async (url: string) => {
    const { pathname, searchParams } = path(url);
    if (pathname.endsWith('/overview')) return overview();
    if (!searchParams.has('cursor')) return count === 0 ? list([segment], 'one') : list([redo]);
    ++count;
    return count === 1 ? list([quiz], 'two')
      : Response.json({ code: 'CURSOR_STALE' }, { status: 409 });
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningActivityHistory, { props: { owner, timeZone } });
  await flushPromises();
  await page.get('.history-more button').trigger('click');
  await flushPromises();
  expect(page.findAll('.history-date')).toHaveLength(1);
  expect(page.findAll('.activity-row')).toHaveLength(2);
  await page.get('.history-more button').trigger('click');
  await flushPromises();
  expect(page.findAll('.activity-row')).toHaveLength(1);
  expect(page.text()).toContain('已重新读取列表');
  expect(page.text()).not.toContain('第 8/10 幕');
  page.unmount();
});

it('handles unlinked records, destination refusal and account changes without leaking old results', async () => {
  let finish!: (value: Response) => void;
  let count = 0;
  const fetch = vi.fn(async (url: string) => {
    if (url.includes('/overview')) return overview();
    if (++count <= 2) return list([segment, { ...quiz, locator: null }]);
    if (count === 3) return new Promise<Response>(resolve => { finish = resolve; });
    return Response.json({}, { status: 401 });
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningActivityHistory, { props: { owner, timeZone, openTarget: async () => false } });
  await flushPromises();
  expect(page.findAll('.activity-link')).toHaveLength(1);
  expect(page.findAll('.location-unavailable')).toHaveLength(1);
  await page.get('.activity-link').trigger('click');
  await flushPromises();
  expect(page.get('[role=alert]').text()).toContain('原位置不可用');
  expect(page.findAll('.activity-row')).toHaveLength(2);
  expect(page.findAll('.activity-link')).toHaveLength(0);
  expect(page.get('option[value=banker]').text()).toBe('银行家算法');
  await page.findAll('select')[2]!.setValue('all');
  await page.setProps({ owner: 'other' });
  await flushPromises();
  finish(list([segment]));
  await flushPromises();
  expect(page.get('[role=alert]').text()).toContain('无法访问学习记录');
  expect(page.findAll('.activity-row')).toHaveLength(0);
  await page.setProps({ owner: '' });
  expect(page.findAll('select')).toHaveLength(0);
  expect(page.get('a').attributes('href')).toBe('/history');
  page.unmount();
});


it('revalidates on return and rejects a late page containing revoked activity', async () => {
  let revoked = false;
  let completeLate!: (value: Response) => void;
  let completeOptions!: (value: Response) => void;
  let lateSignal: AbortSignal | undefined;
  const fetch = vi.fn(async (url: string, options: RequestInit) => {
    if (url.includes('/overview')) {
      if (!revoked) return overview();
      return new Promise<Response>(resolve => { completeOptions = resolve; });
    }
    if (path(url).searchParams.has('cursor')) {
      lateSignal = options.signal ?? undefined;
      return new Promise<Response>(resolve => { completeLate = resolve; });
    }
    if (!revoked) return list([redo], 'old');
    return list([{ ...redo, activity_id: 'stack-e13', title: '栈', course_id: 'stack', locator: null }]);
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningActivityHistory, {
    props: { owner, timeZone, openTarget: async () => true }, attachTo: document.body,
  });
  try {
    await flushPromises();
    await page.get('select[aria-label=课程]').setValue('banker');
    await page.get('select[aria-label=活动类型]').setValue('review');
    await flushPromises();
    await page.get('.history-more button').trigger('click');
    await page.get('.activity-link').trigger('click');
    await page.setProps({ active: false });
    revoked = true;
    await page.setProps({ active: true });
    expect(page.findAll('.activity-row')).toHaveLength(0);
    expect(page.find('option[value=banker]').exists()).toBe(false);
    expect(lateSignal?.aborted).toBe(true);
    completeOptions(Response.json({
      ...base,
      courses: base.courses.filter(course => course.course_id === 'stack')
        .map(course => ({ ...course, course_version: 'v1', latest_position: null })),
    }));
    await flushPromises();
    completeLate(list([redo], 'also-stale'));
    await flushPromises();
    expect(page.get('select[aria-label=课程]').element.value).toBe('');
    expect(page.get('select[aria-label=活动类型]').element.value).toBe('review');
    expect(page.findAll('.activity-row')).toHaveLength(1);
    expect(page.get('.activity-row').text()).toContain('栈');
    expect(page.text()).not.toContain('银行家算法');
    expect(page.find('.history-more button').exists()).toBe(false);
  } finally {
    page.unmount();
  }
});

it('replays the authorized next page and restores focus to its record', async () => {
  let snapshot = 0;
  const fetch = vi.fn(async (url: string) => {
    if (url.includes('/overview')) return overview();
    const cursor = path(url).searchParams.get('cursor');
    if (!cursor) return list([segment], 'page-' + ++snapshot);
    return list([redo]);
  });
  vi.stubGlobal('fetch', fetch);
  const page = mount(LearningActivityHistory, {
    props: { owner, timeZone, openTarget: async () => true }, attachTo: document.body,
  });
  try {
    await flushPromises();
    await page.get('select[aria-label=时间范围]').setValue('all');
    await flushPromises();
    await page.get('.history-more button').trigger('click');
    await flushPromises();
    page.get('[data-history-focus="review:e13"]').element.focus();
    await page.get('[data-history-focus="review:e13"]').trigger('click');
    await page.setProps({ active: false });
    await page.setProps({ active: true });
    await flushPromises();
    expect(page.get('select[aria-label=时间范围]').element.value).toBe('all');
    expect(page.findAll('.activity-row')).toHaveLength(2);
    expect(document.activeElement).toBe(page.get('[data-history-focus="review:e13"]').element);
    const cursor = path(fetch.mock.lastCall![0]).searchParams.get('cursor');
    expect(cursor).toBe('page-3');
  } finally {
    page.unmount();
  }
});
