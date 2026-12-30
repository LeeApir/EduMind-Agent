import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/learning-activity.examples.json';
import { abilities, behaviors } from '../src/api/learningProfile';
import LearningProfile from '../src/components/LearningProfile.vue';

const zone = 'Asia/Shanghai';
const overview = { ...examples.api_examples.overview_response, range: '7', time_zone: zone };
const courses = overview.courses.filter(row => row.action === 'analysis')
  .map(row => ({ ...row, course_version: 'v1', latest_position: null }));
const [stack, banker] = courses;
if (!stack || !banker) throw new Error('Two private courses are required');

function snapshot(course: typeof stack, withBasis = false) {
  const result = { course_id: course.course_id, course_version: course.course_version };
  return {
    ...result, state: 'ready', practice_entry: 'practice',
    quiz: { ...result, paper_id: 'paper', submission_id: 'submission',
      version_state: 'current', detail_state: 'full',
      counts: { objective_answered: Number(withBasis), self: 1, blank: 1 } },
    behaviors: Object.fromEntries(Object.keys(behaviors).map(key => [
      key, key === 'hint' ? { state: 'unavailable', count: null } : { state: 'ready', count: Number(withBasis) },
    ])),
    dimensions: Object.keys(abilities).map(ability => {
      const n = Number(withBasis && ability === 'process_tracking');
      return {
        ability, correct_count: n, evidence_count: n, plot_value: n ? 2 / 3 : null,
        attempts: n ? [{ ref: { ...result, source: 'personalized', attempt_id: 'stack-a1' },
          position: 1, result: 'correct', submitted_at: overview.as_of }] : [],
      };
    }),
  };
}

afterEach(() => vi.unstubAllGlobals());

it('renders raw one-question counts and discards a late prior course after selection and signout', async () => {
  const deferred: ((value: Response) => void)[] = [];
  const requests = vi.fn((path: string, init: RequestInit): Promise<Response> => {
    if (path.includes('overview')) return Promise.resolve(Response.json({ ...overview, courses }));
    if (path.includes(banker.course_id)) return new Promise(resolve => deferred.push(resolve));
    expect(init).toMatchObject({ cache: 'no-store', credentials: 'same-origin' });
    return Promise.resolve(Response.json(snapshot(stack, true)));
  });
  vi.stubGlobal('fetch', requests);
  const panel = mount(LearningProfile, { props: { owner: 'learner-01', timeZone: zone }, global: { stubs: ['RouterLink'] } });
  try {
    await flushPromises();
    expect(panel.findAll('svg circle')).toHaveLength(1);
    expect(panel.text()).toContain('1 / 1 答对');
    await panel.get('select').setValue(banker.course_id);
    expect(panel.find('svg').exists()).toBe(false);
    await panel.get('select').setValue(stack.course_id);
    await flushPromises();
    deferred.shift()?.(Response.json(snapshot(banker)));
    await flushPromises();
    expect(panel.findAll('svg circle')).toHaveLength(1);
    await panel.get('select').setValue(banker.course_id);
    await panel.setProps({ owner: '' });
    deferred.shift()?.(Response.json(snapshot(banker)));
    await flushPromises();
    expect(panel.text()).toContain('无法访问学习画像');
    expect(panel.find('select').exists()).toBe(false);
    expect(panel.find('svg').exists()).toBe(false);
    expect(requests.mock.calls.every(([, args]) => !args.method || args.method === 'GET')).toBe(true);
  } finally {
    panel.unmount();
  }
});

it('keeps an older evaluation on failure and only opens a matching original', async () => {
  const ref = { course_id: stack.course_id, course_version: 'v1', source: 'basic_quiz', attempt_id: 's:q' };
  const evaluation = {
    state: 'failed', is_stale: true,
    result: {
      id: 'evaluation', as_of: overview.as_of, snapshot_ref: 'snapshot',
      summary: [{ text: '本题答错。', refs: [ref], positions: [2] }], strengths: [], next_steps: [],
    },
  };
  const requests = vi.fn(async (path: string) => {
    if (path.includes('overview')) return Response.json({ ...overview, courses });
    return Response.json(path.includes(banker.course_id)
      ? { ...snapshot(banker), evaluation } : { ...snapshot(stack, true), evaluation });
  });
  vi.stubGlobal('fetch', requests);
  const panel = mount(LearningProfile, {
    props: { owner: 'learner-01', timeZone: zone },
    global: { stubs: ['RouterLink', 'CourseAnalysisDrawer'] },
  });
  try {
    await flushPromises();
    expect(panel.text()).toContain('本次评价生成失败');
    expect(panel.text()).toContain('上次评价');
    await panel.get('.evaluation button').trigger('click');
    expect(panel.getComponent({ name: 'CourseAnalysisDrawer' }).props('record')).toEqual(ref);
    expect(panel.get('.evaluation router-link-stub').attributes('to')).toBeDefined();
    await panel.get('select').setValue(banker.course_id);
    await flushPromises();
    expect(panel.text()).toContain('学习评价暂不可用');
    expect(panel.text()).not.toContain('本题答错');
    expect(panel.find('.evaluation button').exists()).toBe(false);
    expect(panel.find('course-analysis-drawer-stub').exists()).toBe(false);
    expect(requests).toHaveBeenCalledTimes(3);
  } finally {
    panel.unmount();
  }
});

it('hides the prior profile while rechecking an unavailable original and keeps the readable course', async () => {
  const ref = { course_id: stack.course_id, course_version: 'v1', source: 'basic_quiz', attempt_id: 's:q' };
  const previous = {
    ...snapshot(stack, true),
    evaluation: {
      state: 'ready', is_stale: false,
      result: {
        id: 'evaluation', as_of: overview.as_of, snapshot_ref: 'snapshot',
        summary: [{ text: '本题答错。', refs: [ref], positions: [2] }], strengths: [], next_steps: [],
      },
    },
  };
  let release!: (response: Response) => void;
  const rechecked = new Promise<Response>(resolve => { release = resolve; });
  const requests = vi.fn(async (path: string, init: RequestInit) => {
    expect(init.method ?? 'GET').toBe('GET');
    if (path.includes('/overview')) return Response.json({ ...overview, courses });
    return requests.mock.calls.length <= 2 ? Response.json(previous) : rechecked;
  });
  vi.stubGlobal('fetch', requests);
  const panel = mount(LearningProfile, {
    props: { owner: 'learner-01', timeZone: zone },
    global: { stubs: ['RouterLink', 'CourseAnalysisDrawer'] },
  });
  try {
    await flushPromises();
    await panel.get('.evaluation button').trigger('click');
    panel.getComponent({ name: 'CourseAnalysisDrawer' }).vm.$emit('recordUnavailable');
    await flushPromises();
    expect(panel.text()).toContain('正在读取学习画像');
    expect(panel.text()).not.toContain('本题答错');
    expect(panel.find('svg').exists()).toBe(false);
    expect(panel.find('course-analysis-drawer-stub').exists()).toBe(false);
    release(Response.json(snapshot(stack, true)));
    await flushPromises();
    expect(panel.get('select').element.value).toBe(stack.course_id);
    expect(panel.text()).toContain('1 / 1 答对');
    expect(panel.text()).not.toContain('本题答错');
    expect(requests).toHaveBeenCalledTimes(4);
  } finally {
    panel.unmount();
  }
});
