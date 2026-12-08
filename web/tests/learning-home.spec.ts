import { mount, flushPromises } from '@vue/test-utils';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import Home from '../src/components/LearningHome.vue';
const state = vi.hoisted(() => ({ owner: 'owner', posts: [] as RequestInit[], failed: false }));
vi.mock('../src/api/catalog', () => ({ ensureCatalogSession: vi.fn(async () => ({ owner: state.owner, csrf: 'csrf' })), loadCatalog: vi.fn(async () => ({ status: 'ready', releases: [] })) }));
beforeEach(() => {
  state.owner = 'owner'; state.posts = []; state.failed = false; sessionStorage.clear();
  vi.stubGlobal('fetch', vi.fn(async (_path: string, init?: RequestInit) => {
    if (_path === '/api/demo-courses') return new Response(null, { status: 404 });
    if (init?.method === 'POST') { state.posts.push(init); if (state.failed) throw new Error('network'); return new Response(JSON.stringify({ course_id: 'c1', operation_id: 'op1' }), { status: 201 }); }
    return new Response(JSON.stringify({ items: [], next_cursor: null }));
  }));
});
afterEach(() => vi.unstubAllGlobals());
describe('goal-driven home', () => {
  it('shows truthful empty state, optional language, never generates on load', async () => {
    const w = mount(Home, { props: { mode: 'dynamic' } }); await flushPromises();
    expect(w.find('.course-card').exists()).toBe(false);
    expect(w.text()).toContain('还没有自由课程'); expect(w.text()).not.toContain('已学 1 / 6'); expect(state.posts).toHaveLength(0);
    await w.get('textarea').setValue('解释任意目标'); await w.get('form').trigger('submit'); await flushPromises();
    expect(w.emitted('open')?.[0]).toEqual(['c1', 'op1']);
    expect(JSON.parse(String(state.posts[0]!.body))).toEqual({ goal: '解释任意目标', teaching_language: 'zh-CN', code_language: 'c' });
  });
  it('preserves goal when unavailable and does not POST', async () => {
    const w = mount(Home, { props: { mode: 'catalog_only' } }); await flushPromises(); await w.get('textarea').setValue('保留目标');
    await w.get('form').trigger('submit'); expect(w.get('[role=alert]').text()).toContain('当前只开放'); expect(state.posts).toHaveLength(0);
    expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('保留目标');
  });
  it('reuses one exact key after uncertain failure, refresh and repeated click', async () => {
    state.failed = true; let w = mount(Home, { props: { mode: 'dynamic' } }); await flushPromises(); await w.get('textarea').setValue('同一个目标');
    await w.get('form').trigger('submit'); await w.get('form').trigger('submit'); await flushPromises();
    expect(state.posts).toHaveLength(1); const key = (state.posts[0]!.headers as Record<string,string>)['Idempotency-Key'];
    w.unmount(); w = mount(Home, { props: { mode: 'dynamic' } }); await flushPromises();
    expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('同一个目标'); state.failed = false;
    await w.get('form').trigger('submit'); await flushPromises();
    expect((state.posts[1]!.headers as Record<string,string>)['Idempotency-Key']).toBe(key);
    await w.get('form').trigger('submit'); await flushPromises(); expect(state.posts).toHaveLength(2);
    await w.get('textarea').setValue('新的目标'); await w.get('form').trigger('submit'); await flushPromises(); expect((state.posts[2]!.headers as Record<string,string>)['Idempotency-Key']).not.toBe(key);
  });
  it('blocks a changed identity and retains the current goal', async () => {
    const w = mount(Home, { props: { mode: 'dynamic' } }); await flushPromises(); await w.get('textarea').setValue('我的目标'); state.owner = 'other';
    await w.get('form').trigger('submit'); await flushPromises(); expect(state.posts).toHaveLength(0); expect(w.text()).toContain('身份已变化');
  });
  it('renders server records as private drafts with unknown learning progress', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ items: [{course_id:'c1',original_goal:'<script>unsafe</script>',course_kind:'ai_draft',endorsement:'unendorsed',head_version:2,created_at:''}], next_cursor:null })));
    const w = mount(Home, { props: { mode:'catalog_only' } }); await flushPromises(); expect(w.text()).toContain('未签核'); expect(w.find('script').exists()).toBe(false);
    await w.findAll('button').find(b => b.text().includes('继续学习'))!.trigger('click'); expect(w.emitted('open')?.[0]).toEqual(['c1','']);
  });
});

it('opens only the listed, ready T131 course as a classroom without generating', async () => {
  const { t131 } = await import('../src/lessons/t131');
  for (const version of [1, 2]) {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({
      items: [{course_id:t131.course,original_goal:'二分查找',course_kind:'ai_draft',endorsement:'unendorsed',head_version:version,created_at:''}],next_cursor:null
    })));
    const w = mount(Home,{props:{mode:'catalog_only'}});
    await flushPromises();
    const button = w.get('.course-cards article button');
    expect(button.text()).toBe(version === 2 ? '进入课堂' : '继续学习 →');
    await button.trigger('click');
    expect(w.emitted(version === 2 ? 'classroom' : 'open')).toHaveLength(1);
    w.unmount();
  }
  expect(state.posts).toHaveLength(0);
});

it('offers a reopen for a course-only bookmark and removes a revoked one', async () => {
  const { saveBookmark, readBookmark, atCue } = await import('../src/lessons/bookmark');
  const { t131, binaryPlan } = await import('../src/lessons/t131');
  const course = {course_id:t131.course,original_goal:'二分查找',course_kind:'ai_draft',endorsement:'unendorsed',head:null};
  let accessible = true;
  vi.mocked(fetch).mockImplementation(async url => String(url) === '/api/demo-courses' ? new Response(null, { status: 404 }) : String(url).includes('?')
    ? new Response(JSON.stringify({items:[],next_cursor:null}))
    : new Response(JSON.stringify(course),{status:accessible ? 200 : 404}));
  saveBookmark(state.owner,{course:t131.course});
  let w = mount(Home,{props:{mode:'catalog_only'}});
  await flushPromises();
  expect(w.get('[aria-labelledby="recent-title"]').text()).toContain('再次打开');
  expect(w.get('[aria-labelledby="recent-title"]').text()).not.toContain('排除右段');
  w.unmount();
  accessible = false;
  saveBookmark(state.owner,atCue(binaryPlan, 2));
  w = mount(Home,{props:{mode:'catalog_only'}});
  await flushPromises();
  expect(w.get('[aria-labelledby="recent-title"]').text()).toContain('打开课程后，可以从这里继续');
  expect(readBookmark(state.owner)).toBeNull();
  w.unmount();
});

it('filters only the current visitor’s loaded courses and keeps an empty search recoverable', async () => {
  const { stackPlan } = await import('../src/lessons/t127');
  const { binaryPlan } = await import('../src/lessons/t131');
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({
    items: [binaryPlan, stackPlan].map(plan => ({
      course_id: plan.course, original_goal: plan.goal, head_version: plan.version,
      course_kind: 'ai_draft', endorsement: 'unendorsed', created_at: '',
    })),
    next_cursor: null,
  }));
  const w = mount(Home, { props: { mode: 'catalog_only' } });
  await flushPromises();
  const displayed = () => w.findAll('.course-card h3').map(title => title.text());
  expect(displayed()).toEqual(['栈与后进先出', '二分查找']);
  const search = w.get('form[role="search"]');
  await search.get('input').setValue('ｐｏｐ');
  await search.trigger('submit');
  expect(displayed()).toEqual(['栈与后进先出']);
  await w.get('.course-card button').trigger('click');
  expect(w.emitted('classroom')).toEqual([[stackPlan.course, '']]);
  await search.get('input').setValue('未知课程');
  await search.trigger('submit');
  expect(w.get('.search-feedback').text()).toContain('暂时没有匹配');
  expect(displayed()).toHaveLength(2);
  w.unmount();
});

it('directs visitors to the local test catalog from the home page', async () => {
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({
    items: [{ course_id: 'incomplete', original_goal: '仅完成大纲', course_kind: 'ai_draft',
      endorsement: 'unendorsed', head_version: 1, created_at: '' }],
    next_cursor: null,
  }));
  const w = mount(Home, { props: { mode: 'catalog_only', testCourseCatalog: true } });
  await flushPromises();
  const section = w.get('[aria-labelledby="course-list-title"]');
  expect(section.findAll('article')).toHaveLength(0);
  expect(section.text()).not.toContain('仅完成大纲');
  expect(vi.mocked(fetch).mock.calls.some(([url]) => url === '/api/demo-courses')).toBe(false);
  expect(section.get('.text-action').text()).toBe('打开测试课程目录');
  await section.get('.text-action').trigger('click');
  expect(w.emitted('catalog')).toHaveLength(1);
  w.unmount();
});

it('keeps the OM request key after an unconfirmed submit and reload', async () => {
  const course = 'fbd23548-7526-4a95-89f1-9d53fd7546ae';
  const job = '77f1dc14-d442-42c1-8404-017d7cda2f8f';
  vi.mocked(fetch).mockImplementation(async (path, init) => {
    if (path === '/api/demo-courses') return new Response(null, { status: 404 });
    if (init?.method === 'POST') {
      expect(path).toBe('/api/om-course-jobs');
      expect(JSON.parse(String(init.body))).toEqual({ goal: '学习头插法' });
      state.posts.push(init);
      if (state.posts.length === 1) throw new Error('network');
      return Response.json({
        job_id: job, course_id: course, goal: '学习头插法', status: 'running',
        stage: 'outline', error_code: null,
      });
    }
    return Response.json({ items: [], next_cursor: null });
  });
  const props = { mode: 'dynamic' as const, generationAvailable: false, omGenerationAvailable: true };
  let home = mount(Home, { props });
  await flushPromises();
  await home.get('textarea').setValue('学习头插法');
  await home.get('form').trigger('submit');
  await flushPromises();
  expect(home.get('[role="alert"]').text()).toContain('暂时无法确认提交');
  home.unmount();
  home = mount(Home, { props });
  await flushPromises();
  await home.get('form').trigger('submit');
  await flushPromises();
  expect(state.posts).toHaveLength(2);
  expect(new Headers(state.posts[1]!.headers).get('Idempotency-Key'))
    .toBe(new Headers(state.posts[0]!.headers).get('Idempotency-Key'));
  expect(home.emitted('omJob')).toEqual([[course]]);
  home.unmount();
});

it('finds an unfinished course on returning home and reopens its progress', async () => {
  const course = 'e2f8e4d2-a249-4e92-9079-814ec966f703';
  const job = {
    job_id: '77f1dc14-d442-42c1-8404-017d7cda2f8f', course_id: course,
    goal: '我要学习进程和线程的区别', status: 'failed', stage: 'scene-content',
    error_code: 'ENGINE_REJECTED_OUTPUT',
    progress: {
      scenes: [{ id: 'a', type: 'slide', title: '进程', order: 1 }],
      completed: 0, scene_order: 1, calls_used: 2, call_limit: 25,
    },
  };
  let unfinished = false;
  vi.mocked(fetch).mockImplementation(async (path, init) => {
    expect(init?.method).toBeUndefined();
    return path === '/api/om-course-jobs'
      ? Response.json(unfinished ? [job] : [])
      : Response.json({ items: [], next_cursor: null });
  });
  const w = mount(Home, { props: { mode: 'dynamic', omGenerationAvailable: true } });
  await flushPromises();
  expect(w.find('[aria-labelledby="generation-records-title"]').exists()).toBe(false);
  await w.setProps({ active: false });
  unfinished = true;
  await w.setProps({ active: true });
  await flushPromises();
  const record = w.get('[aria-labelledby="generation-records-title"]');
  expect(record.text()).toContain(job.goal);
  expect(record.text()).toContain('生成失败');
  await record.findAll('button').find(button => button.text() === '查看进度')!.trigger('click');
  expect(w.emitted('omJob')).toEqual([[course]]);
  unfinished = false;
  await record.findAll('button').find(button => button.text() === '刷新生成记录')!.trigger('click');
  await flushPromises();
  expect(w.find('[aria-labelledby="generation-records-title"]').exists()).toBe(false);
  w.unmount();
});
