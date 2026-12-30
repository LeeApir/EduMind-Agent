import { mount, flushPromises } from '@vue/test-utils';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { cases } from '../../docs/api/course-library.examples.json';
import Home from '../src/components/LearningHome.vue';
const state = vi.hoisted(() => ({ owner: 'owner', posts: [] as RequestInit[], failed: false }));
vi.mock('../src/api/catalog', () => ({ ensureCatalogSession: vi.fn(async () => ({ owner: state.owner, csrf: 'csrf' })), loadCatalog: vi.fn(async () => ({ status: 'ready', releases: [] })) }));
beforeEach(() => {
  state.owner = 'owner'; state.posts = []; state.failed = false; sessionStorage.clear();
  vi.stubGlobal('fetch', vi.fn(async (_path: string, init?: RequestInit) => {
    if (_path === '/api/course-library/folders') return Response.json({ items: [] });
    if (init?.method === 'POST') { state.posts.push(init); if (state.failed) throw new Error('network'); return new Response(JSON.stringify({ course_id: 'c1', operation_id: 'op1' }), { status: 201 }); }
    return Response.json({ scope: 'personal', items: [], next_cursor: null });
  }));
});
afterEach(() => vi.unstubAllGlobals());
describe('goal-driven home', () => {
  it('shows the empty state and saves a goal without starting the retired chain', async () => {
    for (const mode of ['dynamic', 'catalog_only'] as const) {
      const w = mount(Home, { props: { mode } }); await flushPromises();
      expect(w.find('.course-card').exists()).toBe(false);
      expect(w.text()).toContain('还没有个人课程'); expect(w.text()).not.toContain('已学 1 / 6');
      await w.get('textarea').setValue('保留目标'); await w.get('form').trigger('submit');
      expect(w.get('[role=status]').text()).toContain('目标已保存在此标签页');
      expect(state.posts).toHaveLength(0); w.unmount();
    }
  });
  it('keeps input and reports failed storage accurately', async () => {
    const w = mount(Home, { props: { mode: 'dynamic' } }); await flushPromises();
    const originalStorage = sessionStorage;
    vi.stubGlobal('sessionStorage', { getItem: originalStorage.getItem.bind(originalStorage), setItem: () => { throw new Error('quota'); } });
    try {
      await w.get('textarea').setValue('保留目标'); await w.get('form').trigger('submit');
      expect(w.get('[role=status]').text()).toContain('未能保存，刷新前请复制目标');
      expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('保留目标');
      expect(state.posts).toHaveLength(0);
    } finally { vi.stubGlobal('sessionStorage', originalStorage); w.unmount(); }
  });
  it('blocks a changed identity and retains the current goal', async () => {
    const w = mount(Home, { props: { mode: 'dynamic', courseGenerationAvailable: true } }); await flushPromises(); await w.get('textarea').setValue('我的目标'); state.owner = 'other';
    await w.get('form').trigger('submit'); await flushPromises(); expect(state.posts).toHaveLength(0); expect(w.text()).toContain('身份已变化');
  });
});

const pages = cases.recent_all_pages.steps.map(step => step.response);
const personal = { mode: 'catalog_only' as const };
const shared = cases.identities.steps.find(step => step.path === '/api/course-library?scope=shared')!.response;
const folders = cases.organize.steps.find(step => step.path === '/api/course-library/folders')!.response;

it('uses server order and keeps same-name courses, failed jobs and old courses without bookmarks', async () => {
  vi.mocked(fetch).mockImplementation(async path => {
    const url = new URL(String(path), 'https://example.test');
    if (url.pathname.endsWith('/folders')) return Response.json(folders);
    const cursor = url.searchParams.get('cursor');
    return Response.json(pages.find((_, i) => i === 0 ? !cursor : pages[i - 1]?.next_cursor === cursor));
  });
  const w = mount(Home, { props: personal });
  await flushPromises();
  expect(w.get('.course-cards button').classes()).toContain('folder-card');
  for (let i = 1; i < pages.length; i++) {
    await w.get('.more').trigger('click');
    await flushPromises();
  }
  expect(w.findAll('.course-card')).toHaveLength(8);
  expect(w.findAll('.course-card strong').filter(card => card.text() === '栈与后进先出')).toHaveLength(2);
  expect(w.text()).toContain('二分查找旧课');
  expect(w.text()).toContain('生成失败');
  expect(w.text()).toContain('测验准备失败');
  await w.get('.course-card').trigger('click');
  expect(w.emitted('personal')).toEqual([[pages[0]!.items[0]]]);
  expect(state.posts).toHaveLength(0);
  w.unmount();
});

it('uses only shared rows for guests and prompts for login before switching', async () => {
  vi.mocked(fetch).mockResolvedValueOnce(Response.json(shared));
  const w = mount(Home, { props: { ...personal, allowPrivate: false } });
  await flushPromises();
  const scope = w.get('[aria-label="课程范围与排序"]');
  expect(scope.text()).toContain('共享课程');
  expect(w.find('[aria-label="筛选状态"]').exists()).toBe(false);
  expect(w.findAll('.course-card')).toHaveLength(2);
  await w.get('.course-card').trigger('click');
  expect(w.emitted('shared')).toHaveLength(1);
  await scope.trigger('click');
  await w.get('.options button').trigger('click');
  expect(w.emitted('requestLibraryLogin')).toHaveLength(1);
  expect(scope.text()).toContain('共享课程');
  expect(vi.mocked(fetch).mock.calls.map(([path]) => path)).toEqual(['/api/course-library?scope=shared&sort=recent']);
  w.unmount();
});

it('discards delayed personal responses and clears filters on scope change', async () => {
  let release: (response: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(async path => {
    if (String(path).endsWith('/folders')) return Response.json(folders);
    if (String(path).includes('shared')) return Response.json(shared);
    return new Promise(resolve => { release = resolve; });
  });
  const w = mount(Home, { props: personal });
  await flushPromises();
  await w.get('[aria-label="课程范围与排序"]').trigger('click');
  await w.get('.options button:nth-child(2)').trigger('click');
  await flushPromises();
  release(Response.json(pages[0]));
  await flushPromises();
  expect(w.findAll('.course-card')).toHaveLength(2);
  expect(w.findAll('.folder-card')).toHaveLength(0);
  expect(w.text()).not.toContain('银行家算法 ·');
  w.unmount();
});

it('retries failed pages and replaces stale cursor results without mixing snapshots', async () => {
  let reads = 0;
  vi.mocked(fetch).mockImplementation(async path => {
    if (String(path).endsWith('/folders')) return Response.json(folders);
    if (String(path).includes('/covers/')) return new Response(null, { status: 204 });
    reads++;
    if (reads === 2) return Response.json({}, { status: 503 });
    if (reads === 3) return Response.json({ code: 'CURSOR_STALE' }, { status: 409 });
    return Response.json(reads === 1 ? pages[0] : pages[2]);
  });
  const w = mount(Home, { props: personal });
  await flushPromises();
  await w.get('.more').trigger('click');
  await flushPromises();
  expect(w.findAll('.course-card')).toHaveLength(3);
  await w.get('.notice button').trigger('click');
  await flushPromises();
  expect(w.findAll('.course-card')).toHaveLength(2);
  expect(w.text()).toContain('二分查找旧课');
  expect(w.text()).not.toContain('栈与后进先出');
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
  const props = { mode: 'dynamic' as const, courseGenerationAvailable: true };
  let home = mount(Home, { props });
  await flushPromises();
  await home.get('textarea').setValue('学习头插法');
  expect(home.get('form').text()).not.toContain('可能重复计费');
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
  expect(home.emitted('generationJob')).toEqual([[course]]);
  home.unmount();
});

it('submits only once while awaiting and handing off an accepted classroom', async () => {
  const course = 'e2f8e4d2-a249-4e92-9079-814ec966f703';
  const goal = '学习安全性检查';
  let resolveRequest: (response: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(async (_path, init) => {
    if (init?.method === 'POST') {
      state.posts.push(init);
      return new Promise(resolve => { resolveRequest = resolve; });
    }
    return Response.json({ items: [], next_cursor: null });
  });
  const w = mount(Home, { props: { mode: 'dynamic', courseGenerationAvailable: true } });
  await flushPromises();
  const form = w.get('.goal-composer');
  const field = w.get('textarea');
  await field.setValue(goal);
  await field.trigger('compositionstart');
  await form.trigger('submit');
  expect(state.posts).toHaveLength(0);
  await field.trigger('compositionend');
  await Promise.all([form.trigger('submit'), form.trigger('submit')]);
  await flushPromises();
  expect(state.posts).toHaveLength(1);
  expect(JSON.parse(String(state.posts[0]?.body))).toEqual({ goal });
  resolveRequest(Response.json({
    job_id: '77f1dc14-d442-42c1-8404-017d7cda2f8f', course_id: course, goal,
    status: 'running', stage: 'outline', error_code: null,
  }));
  await flushPromises();
  expect(w.emitted('generationJob')).toEqual([[course]]);
  await form.trigger('submit');
  expect(state.posts).toHaveLength(1);
  expect(w.emitted('generationJob')).toEqual([[course], [course]]);
  w.unmount();
});

describe('personal library organization', () => {
  const folder = { id: 'f', name: '算法', icon: null, color: '#123abc', revision: 3, course_count: 0 };
  function library(write: (path: string, init: RequestInit) => Response) {
    vi.mocked(fetch).mockImplementation(async (path, init) => {
      if (path === '/api/auth/session') {
        return Response.json({ user: { id: state.owner, is_guest: false }, csrf_token: 'token' });
      }
      if (init?.method) return write(String(path), init);
      if (path === '/api/course-library/folders') return Response.json({ items: [folder] });
      return Response.json({ scope: 'personal', items: [pages[0]!.items[0]], next_cursor: null });
    });
    return mount(Home, { props: personal });
  }

  it('opens eligible practice from the title menu without changing the course', async () => {
    const write = vi.fn();
    const w = library(write);
    await flushPromises();
    expect(w.find('.practice').exists()).toBe(false);
    await w.get('[data-key] .toggle').trigger('click');
    await w.get('.choices .practice').trigger('click');
    expect(w.emitted('practice')).toEqual([[pages[0]!.items[0]]]);
    expect(w.emitted('personal')).toBeUndefined();
    expect(write).not.toHaveBeenCalled();
    w.unmount();
  });

  it('previews without writing and retries an unconfirmed creation with the same key', async () => {
    const writes: RequestInit[] = [];
    const w = library((_, init) => {
      writes.push(init);
      if (writes.length === 1) throw new Error('lost response');
      return Response.json({ ...folder, id: 'b', name: '新建' });
    });
    await flushPromises();
    const create = w.get('[aria-label="新建文件夹"]');
    await create.trigger('click');
    expect(w.findAll('.colors button')).toHaveLength(8);
    expect(w.findAll('.icons svg')).toHaveLength(12);
    await w.get('.field input').setValue('取消');
    expect(w.get('.preview strong').text()).toBe('取消');
    await w.get('.close').trigger('click');
    expect(writes).toHaveLength(0);
    await create.trigger('click');
    await w.get('.field input').setValue(' 新建 ');
    await w.get('.colors input').setValue('#123abc');
    await w.get('.icons button:last-child').trigger('click');
    await w.get('.library form').trigger('submit');
    await flushPromises();
    expect(w.get('.library [role=alert]').text()).toContain('无法确认');
    await w.get('.library form').trigger('submit');
    await flushPromises();
    expect(writes).toHaveLength(2);
    expect(writes[0]?.headers).toMatchObject({ 'X-CSRF-Token': 'token', 'Idempotency-Key': expect.any(String) });
    expect(writes[0]?.headers).toEqual(writes[1]?.headers);
    expect(JSON.parse(String(writes[0]?.body))).toEqual({ name: '新建', color: '#123abc', icon: null });
    w.unmount();
  });

  it('reloads on revision conflict and blocks a changed identity before writing', async () => {
    const write = vi.fn(() => Response.json({ code: 'STALE_REVISION' }, { status: 409 }));
    const w = library(write);
    await flushPromises();
    for (const owner of ['owner', 'other']) {
      await w.get('[data-key] .toggle').trigger('click');
      expect(w.get('.choices').text()).not.toContain('删除');
      await w.findAll('.choices button').find(b => b.text() === '重命名')!.trigger('click');
      await w.get('.field input').setValue('新标题');
      state.owner = owner;
      await w.get('.library form').trigger('submit');
      await flushPromises();
      expect(w.get('.feedback').text()).toContain(owner === 'owner' ? '核对最新列表' : '账号');
      expect(write).toHaveBeenCalledTimes(1);
    }
    expect(w.find('.course-card').exists()).toBe(false);
    w.unmount();
  });

  it('uses the selected course revision for drag and only deletes a folder after confirmation', async () => {
    const writes: [string, RequestInit][] = [];
    const w = library((path, init) => {
      writes.push([path, init]);
      return Response.json(init.method === 'DELETE' ? { folder_id: 'f', detached_count: 1 } : pages[0]!.items[0]);
    });
    await flushPromises();
    await w.get('[data-key]').trigger('dragstart');
    await w.get('.folder-card').trigger('drop');
    await flushPromises();
    expect(JSON.parse(String(writes[0]?.[1].body))).toEqual({ revision: 0, folder_id: 'f' });
    await w.get('.toggle').trigger('click');
    await w.get('.choices button:last-child').trigger('click');
    expect(w.get('.library dialog').text()).toContain('课程将保留');
    expect(writes).toHaveLength(1);
    await w.get('.library form').trigger('submit');
    await flushPromises();
    expect(writes[1]).toEqual(['/api/course-library/folders/f?revision=3', expect.objectContaining({ method: 'DELETE' })]);
    expect(w.get('.course-card').text()).toContain('栈与后进先出');
    w.unmount();
  });
});

it('opens compact search and restores focus on escape, and sorts from the scope menu', async () => {
  const w = mount(Home, { props: personal, attachTo: document.body });
  await flushPromises();
  const open = w.get('[aria-label="搜索"]');
  expect(w.find('.searchbox').exists()).toBe(false);
  await open.trigger('click');
  await flushPromises();
  const field = w.get('.searchbox input');
  expect(document.activeElement).toBe(field.element);
  await field.setValue('栈');
  await field.trigger('keydown', { key: 'Escape' });
  expect(document.activeElement).toBe(open.element);
  expect(w.find('.searchbox').exists()).toBe(false);
  await w.get('.order button').trigger('click');
  await w.get('.options button:last-child').trigger('click');
  await flushPromises();
  expect(w.get('.order button').text()).toContain('按名称');
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('sort=name'))).toBe(true);
  w.unmount();
});
