import { afterEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { readBasicQuiz } from '../src/api/basicQuiz';
import Product from '../src/ProductApp.vue';
import { workspaceRouter } from './helpers/workspace-router';
import before from '../../docs/api/basic-quiz.before.json';
import after from '../../docs/api/basic-quiz.after.json';

const session = vi.hoisted(() => ({ owner: 'studentA', guest: false, identifier: 'Student A' }));
vi.mock('../src/api/auth', async importOriginal => {
  const original = await importOriginal<typeof import('../src/api/auth')>();
  const read = async () => ({ ...session, csrf: 'fixture', expiresAt: '', remember: false, testCourseCatalog: false });
  return { ...original, ensureSession: read, readSession: read };
});
vi.mock('../src/api/catalog', async importOriginal => ({
  ...await importOriginal<typeof import('../src/api/catalog')>(),
  loadRuntimeScope: async () => ({ mode: 'catalog_only', courseGenerationAvailable: false }),
}));

const course = 'e2f8e4d2-a249-4e92-9079-814ec966f703';
const job = '77f1dc14-d442-42c1-8404-017d7cda2f8f';
const outline = { id: 'a', order: 1, title: '第一幕', type: 'slide' };
const scene = {
  id: 'scene-a', outlineId: outline.id, stageId: course, title: outline.title, order: 1,
  type: 'slide', actions: [{ type: 'speech', text: '讲解' }],
  content: { type: 'slide', canvas: { elements: [] } },
};
const artifact = { title: '课程甲', language_directive: '中文', outlines: [outline], scenes: [scene] };
const generation = {
  job: { job_id: job, course_id: course, goal: '学习', status: 'succeeded', stage: null, error_code: null,
    progress: { scenes: [outline], completed: 1, scene_order: null, calls_used: 3, call_limit: 25 } },
  classroom: artifact,
};
const saved = before.find(e => e.scenario === 'private' && e.method === 'GET'
  && e.path.endsWith('/stack/basic-quiz') && 'draft' in e.response && e.response.draft?.answers.length === 1)!;
const review = after.find(e => e.method === 'GET' && e.path.endsWith('/banker/basic-quiz')
  && 'state' in e.response && e.response.state === 'submitted')!;

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();

});

it('keeps generated course practice URLs and reroutes each tab only within the selected course', async () => {
  const fetch = vi.fn(async (path: string) => {
    if (path.endsWith('/classroom')) return Response.json(generation);
    if (path.endsWith('/basic-quiz')) return Response.json({ ...saved.response, course_id: course });
    return Response.json({ status: 'unavailable', course_id: course });
  });
  vi.stubGlobal('fetch', fetch);
  const router = await workspaceRouter('/courses/' + course + '/practice');
  const w = mount(Product, { global: {
    plugins: [router], stubs: { LearningHome: true, CourseClassroomPlayer: true, CourseHandout: true },
  } });
  await vi.waitFor(() => expect(w.text()).toContain('继续作答'));
  expect(router.currentRoute.value.path).toBe('/courses/' + course + '/practice');
  const tabs = w.get('nav[aria-label="课程导航"]');
  expect(tabs.findAll('button').map(button => button.text())).toEqual(['课堂', '课程讲义', '课后练习', '学习分析']);
  await tabs.findAll('button')[3]!.trigger('click');
  await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/courses/' + course + '/analysis'));
  expect(fetch.mock.calls.some(([path]) => path.endsWith('/analysis'))).toBe(true);
  await tabs.findAll('button')[1]!.trigger('click');
  await flushPromises();
  await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/courses/' + course + '/reading'));
  await tabs.findAll('button')[0]!.trigger('click');
  await flushPromises();
  await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/courses/' + course + '/classroom'));
  expect(fetch.mock.calls.filter(([path]) => path.endsWith('/basic-quiz'))).toHaveLength(1);
  w.unmount();
});

it('rejects other course projections and only presents submitted result counts from the requested course', async () => {
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(Response.json(review.response))
    .mockResolvedValueOnce(Response.json(review.response)));
  const signal = new AbortController().signal;
  await expect(readBasicQuiz('stack', signal)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  await expect(readBasicQuiz('banker', signal)).resolves.toMatchObject({ state: 'submitted' });
  expect(fetch).toHaveBeenLastCalledWith('/api/courses/banker/basic-quiz',
    { cache: 'no-store', credentials: 'same-origin', signal });
});

it('rechecks the fresh course card before allowing an explicit retry with the same course', async () => {
  let allowed = true;
  let projections = 0;
  let resumes = 0;
  const failed = {
    ...generation,
    job: { ...generation.job, status: 'failed', error_code: 'ENGINE_UNAVAILABLE',
      resume_available: true, resume_blocker: null, budget: null },
  };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/course-library/courses/' + course) {
      projections++;
      return Response.json({ course_id: course, classroom: { state: 'failed' },
        actions: allowed ? ['resume_generation'] : [], resume_reason: allowed ? null : 'paused' });
    }
    if (path.endsWith('/classroom')) return Response.json(failed);
    if (init?.method === 'POST' && path.endsWith('/resume')) {
      resumes++;
      expect(path).toBe('/api/om-course-jobs/' + course + '/resume');
      expect((init.headers as Headers).get('Idempotency-Key')).toBeTruthy();
      return Response.json(failed.job, { status: 202 });
    }
    return Response.json({}, { status: 404 });
  }));
  const router = await workspaceRouter('/courses/' + course + '/classroom');
  const w = mount(Product, { global: {
    plugins: [router], stubs: { LearningHome: true, CourseClassroomPlayer: true, CourseHandout: true },
  } });
  const button = (label: string) => w.findAll('button').find(item => item.text() === label);
  await vi.waitFor(() => expect(button('继续生成')).toBeTruthy());
  expect(resumes).toBe(0);
  allowed = false;
  await button('继续生成')!.trigger('click');
  await vi.waitFor(() => expect(w.text()).toContain('当前生成服务已暂停'));
  expect(projections).toBe(2);
  expect(resumes).toBe(0);
  expect(button('继续生成')).toBeUndefined();
  allowed = true;
  await button('重新读取进度')!.trigger('click');
  await vi.waitFor(() => expect(button('继续生成')).toBeTruthy());
  await Promise.all([button('继续生成')!.trigger('click'), button('继续生成')!.trigger('click')]);
  await vi.waitFor(() => expect(resumes).toBe(1));
  w.unmount();
});

it('redirects only bare catalog routes to the shared grid and preserves explicit targets', async () => {
  const router = await workspaceRouter('/catalog');
  expect(router.currentRoute.value.fullPath).toBe('/?library=shared');
  for (const path of ['/catalog?release=' + course + '&anchor=stack', '/catalog?anchor=stack', '/history', '/history/test-courses']) {
    await router.push(path);
    expect(router.currentRoute.value.fullPath).toBe(path);
  }
});

it('rechecks the personal heading on reentry and ignores a late name after restoration', async () => {
  let release!: () => void;
  let title = '我的栈课';
  let reads = 0;
  vi.stubGlobal('fetch', async (path: string) => {
    if (path.endsWith('/classroom')) return Response.json(generation);
    if (path.endsWith('/course-library/courses/' + course)) {
      const card = { course_id: course, display_title: title, actions: [], classroom: {} };
      if (++reads === 2) await new Promise<void>(resolve => { release = resolve; });
      return Response.json(card);
    }
    return Response.json({ status: 'unavailable' });
  });
  const url = '/courses/' + course + '/classroom';
  const router = await workspaceRouter(url);
  const w = mount(Product, { global: {
    plugins: [router], stubs: { LearningHome: true, CourseClassroomPlayer: true, CourseHandout: true },
  } });
  const heading = () => w.get('.progressive-header h1').text();
  await vi.waitFor(() => expect(heading()).toBe(title));
  await router.push('/');
  await router.push(url);
  await vi.waitFor(() => expect(reads).toBe(2));
  await router.push('/');
  title = artifact.title;
  await router.push(url);
  await vi.waitFor(() => expect(reads).toBe(3));
  release();
  await flushPromises();
  expect(heading()).toBe(artifact.title);
  w.unmount();
});

it('requires fresh consent per revision, polls protection without granting itself permission and resumes only once', async () => {
  const projection = {
    ...generation.job, policy: 'step', scheduler_version: 2, revision: 44,
    progress: { ...generation.job.progress, call_limit: null },
    status: 'failed', budget: null, resume_available: false,
    continuation: { next: { kind: 'publish', scene_order: null }, reason: 'protection_wait',
      retry_at: '2020-01-01T00:00:00Z', confirm_cost: false },
  };
  const writes: RequestInit[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path.endsWith('/classroom')) return Response.json({ job: projection, classroom: artifact });
    if (path.endsWith('/resume')) {
      writes.push(init);
      Object.assign(projection, { revision: 47, status: 'queued', resume_available: false,
        auto_recovering: true, continuation: { ...projection.continuation, reason: 'retry_backoff', confirm_cost: false } });
      return Response.json(projection, { status: 202 });
    }
    if (path.endsWith('/courses/' + course)) return Response.json({
      course_id: course, classroom: { state: 'failed' }, actions: ['resume_generation'],
    });
    return Response.json({}, { status: 404 });
  }));
  const router = await workspaceRouter('/courses/' + course + '/classroom');
  const w = mount(Product, { global: {
    plugins: [router], stubs: { LearningHome: true, CourseClassroomPlayer: true, CourseHandout: true },
  } });
  const button = (label: string) => w.findAll('button').find(b => b.text() === label)!;
  try {
    await vi.waitFor(() => expect(w.text()).toContain('最早可重试时间'));
    expect(button('继续生成').attributes('disabled')).toBeDefined();
    Object.assign(projection, { resume_available: true, revision: 45 });
    Object.assign(projection.continuation, { reason: 'cost_confirmation', confirm_cost: true, retry_at: null });
    await button('重新读取进度').trigger('click');
    await vi.waitFor(() => expect(button('继续生成').attributes('disabled')).toBeUndefined());
    await button('继续生成').trigger('click');
    await button('取消').trigger('click');
    expect(writes).toHaveLength(0);
    await button('继续生成').trigger('click');
    projection.revision++;
    await button('我接受重复计费风险并继续').trigger('click');
    await vi.waitFor(() => expect(w.text()).toContain('本次没有提交'));
    expect(writes).toHaveLength(0);
    await button('继续生成').trigger('click');
    const yes = button('我接受重复计费风险并继续');
    await Promise.all([yes.trigger('click'), yes.trigger('click')]);
    await vi.waitFor(() => expect(w.text()).toContain('自动恢复中'));
    expect(writes).toHaveLength(1);
    expect(writes[0]?.body).toBe('{"accept_duplicate_charge":true}');
    expect(new Headers(writes[0]?.headers).get('X-Course-Revision')).toBe('46');
    expect(w.text()).not.toMatch(/retry_backoff|token|额度/);
  } finally { w.unmount(); }
});

it.each(['allowed', 'not_safe', 'paused', 'changed', 'foreign', 'unknown', 'revoked'])(
  'checks historical classroom binding before sending the original command (%s)', async scenario => {
    const posts: unknown[] = [];
    const failed = {
      ...generation,
      job: { ...generation.job, scheduler_version: 2, policy: 'step', revision: 8,
        status: 'failed', error_code: scenario === 'unknown' ? 'UNKNOWN_RESULT' : 'INTERRUPTED',
        resume_available: false, resume_blocker: 'OM_RESUME_UNAVAILABLE', budget: null,
        continuation: { reason: 'authorization_required', next: { kind: 'publish', scene_order: null } },
        progress: { ...generation.job.progress, call_limit: null },
      },
    };
    const fetcher = vi.fn(async (path: string, init: RequestInit) => {
      if (path.includes('/course-library/courses/')) return Response.json({
        course_id: course, classroom: { state: 'failed' }, actions: ['resume_generation'],
        resume_reason: ['not_safe', 'paused'].includes(scenario) ? scenario : null,
      });
      if (path.endsWith('/classroom')) return Response.json(failed);
      if (path.includes('/dispatch-scopes?')) return Response.json({ scopes: [{
        purpose: 'classroom', state: 'available', scope_id: 'scope', model_id: 'fixture-model',
        base_url: 'https://fixture.invalid', data_categories: ['learning_goal'],
      }] });
      if (init?.method === 'POST') {
        posts.push(JSON.parse(String(init.body)));
        if (path.endsWith('/dispatch-permissions')) return scenario === 'revoked'
          ? Response.json({ code: 'SCOPE_STALE' }, { status: 409 })
          : Response.json({ id: 'permission', state: 'active' });
        return Response.json(failed.job, { status: 202 });
      }
      return Response.json({}, { status: 404 });
    });
    vi.stubGlobal('fetch', fetcher);
    const router = await workspaceRouter('/courses/' + course + '/classroom');
    const w = mount(Product, { global: {
      plugins: [router], stubs: { LearningHome: true, CourseClassroomPlayer: true, CourseHandout: true },
    } });
    const button = (label: string) => w.findAll('button').find(item => item.text() === label);
    try {
      await vi.waitFor(() => expect(w.text()).toContain('需要重新确认生成授权'));
      await flushPromises();
      expect(button('继续生成')).toBeUndefined();
      if (['not_safe', 'paused', 'unknown'].includes(scenario)) {
        expect(button('用当前模型继续课堂')).toBeUndefined();
        expect(posts).toEqual([]);
        return;
      }
      const dialog = w.get('dialog[aria-label="确认学习外发授权"]').element as HTMLDialogElement;
      dialog.showModal = () => { dialog.open = true; };
      dialog.close = () => { dialog.open = false; };
      await button('用当前模型继续课堂')!.trigger('click');
      await flushPromises();
      expect(dialog.open).toBe(true);
      if (scenario === 'changed') failed.job.revision++;
      if (scenario === 'foreign') session.owner = 'studentB';
      await button('确认授权并继续')!.trigger('click');
      await flushPromises();
      expect(posts).toEqual(scenario === 'foreign' ? [] : [
        { accepted: true, scope_ids: ['scope'] },
        ...(scenario === 'allowed' ? [{ account_permission_id: 'permission' }] : []),
      ]);
    } finally {
      session.owner = 'studentA';
      w.unmount();
      sessionStorage.clear();
    }
  },
);
