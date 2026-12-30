import { workspaceRouter } from './helpers/workspace-router';
import { mount, flushPromises } from '@vue/test-utils';
import { describe, it, expect, vi } from 'vitest';
import Shell from '../src/components/WorkspaceShell.vue';
import State from '../src/components/WorkspaceState.vue';
import Product from '../src/ProductApp.vue';
vi.mock('../src/api/catalog', async importOriginal => ({
  ...await importOriginal<typeof import('../src/api/catalog')>(),
  loadRuntimeScope: vi.fn(async () => ({ mode: 'catalog_only', courseGenerationAvailable: false })),
  ensureCatalogSession: vi.fn(async () => ({ owner: 'owner', csrf: 'csrf' })),
}));
vi.mock('../src/api/auth', async importOriginal => {
  const original = await importOriginal<typeof import('../src/api/auth')>();
  const read = vi.fn(async () => ({
    owner: 'owner', csrf: 'csrf', guest: false, identifier: 'Lee',
    expiresAt: '', remember: false, testCourseCatalog: false,
  }));
  return { ...original, ensureSession: read, readSession: read };
});
describe('workspace shell', () => {
  it('keeps one desktop brand control, remembers its collapsed state and focuses the new page', async () => {
    const preference = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => preference.get(key),
      setItem: (key: string, value: string) => preference.set(key, value),
    });
    const w = mount(Shell, { props: { page: 'learning' }, slots: { default: '<h1>学习</h1>' }, attachTo: document.body });
    expect(w.text()).not.toMatch(/题库|学习报告|RAG|辩论|原学习入口/);
    expect(w.findAll('[aria-label="设置"] button').map(button => button.text())).toEqual(['设置']);
    await w.setProps({ dynamic: true });
    expect(w.findAll('nav[aria-label="主导航"] button').map(b => b.text())).toEqual([
      '学习首页', '学习分析', '错题本',
    ]);
    const brand = w.get('.workspace-brand');
    expect(brand.attributes('aria-expanded')).toBe('false');
    expect(w.get('nav[aria-label="主导航"]').text()).not.toMatch(/我的课程|签核课程目录/);
    await brand.trigger('click');
    expect(brand.attributes('aria-label')).toBe('EduMind 学习首页');
    const close = w.get('.workspace-sidebar-toggle');
    expect(document.activeElement).toBe(close.element);
    await close.trigger('click');
    expect(document.activeElement).toBe(brand.element);
    expect(preference.get('edumind:workspace:sidebar')).toBe('collapsed');
    await w.setProps({ page: 'catalog' }); await flushPromises();
    expect(document.activeElement).toBe(w.get('h1').element);
    vi.unstubAllGlobals();
    w.unmount();
  });
  it('opens old profile bookmarks on the learning analysis profile tab', async () => {
    const router = await workspaceRouter('/profile');
    expect(router.currentRoute.value).toMatchObject({
      name: 'learning-analysis', path: '/learning-analysis/profile', params: { view: 'profile' },
    });
  });
  it('keeps the graph bookmark and title outside the main navigation', async () => {
    const router = await workspaceRouter('/graph');
    expect(router.currentRoute.value.name).toBe('graph');
    const w = mount(Shell, { props: { page: 'graph' } });
    expect(w.get('.workspace-topline').text()).toContain('图谱与路径');
    expect(w.get('nav[aria-label="主导航"]').text()).not.toContain('图谱与路径');
    w.unmount();
  });
  it('gates the test directory on the current account capability and clears an open menu on switch', async () => {
    const w = mount(Shell, {
      props: { page: 'tests', account: '甲', accountOwner: 'owner-a', testCourseCatalog: true },
      attachTo: document.body,
    });
    const account = w.get('details').element;
    account.open = true;
    expect(w.get('nav [aria-current]').attributes('aria-label')).toBe('学习首页');
    const directory = w.get('.workspace-account [aria-current]');
    expect(directory.text()).toBe('测试课程目录');
    await directory.trigger('click');
    expect(w.emitted('navigate')).toEqual([['tests']]);
    expect(account.open).toBe(false);
    account.open = true;
    await w.setProps({ account: '乙', accountOwner: 'owner-b', testCourseCatalog: false });
    expect(w.get('details').element.open).toBe(false);
    expect(w.get('.workspace-account').text()).not.toMatch(/甲|测试课程目录/);
    await w.setProps({ account: null, accountOwner: undefined });
    expect(w.find('details').exists()).toBe(false);
    expect(w.get('.workspace-account button').attributes('aria-label')).toBe('登录 / 注册');
    w.unmount();
  });
  it.each(['loading', 'empty', 'unknown', 'forbidden', 'error', 'invalid'] as const)('labels %s and retries read only', async kind => {
    const w = mount(State, { props: { kind, retry: true } });
    expect(w.get('h2').text()).toBeTruthy(); await w.get('button').trigger('click'); expect(w.emitted('retry')).toHaveLength(1);
  });
  it('opens exact history in the current visit and resolves the latest version from a fresh URL', async () => {
    sessionStorage.clear();
    sessionStorage.setItem('edumind:free:location:owner', JSON.stringify({ page: 'history' }));
    vi.stubGlobal('fetch', vi.fn(async (path: string) => path.startsWith('/api/om-course-jobs/') ? new Response(null, { status: 404 }) : Response.json({
      course_id: 'c', original_goal: '课程', course_kind: 'ai_draft', endorsement: 'unendorsed',
      head: { course_id: 'c', version: 2, complete: true, scenes: [{ scene_id: 's2', title: '场景', scene_version_id: 'v2' }], node_links: [] },
    })));
    const router = await workspaceRouter();
    const stubs = {
      LearningHome: { template: '<h1>首页</h1>' },
      LearningHistory: { template: '<button @click="$emit(\'restore\',\'c\',1,\'s\',\'op\')">恢复原记录</button>' },
      CourseWorkspace: { props: ['initialVersion', 'initialScene'], template: '<h1>课程 {{ initialVersion }} {{ initialScene }}</h1>' },
      CourseOutline: { props: ['autoEnter'], template: '<h1>大纲 {{ autoEnter }}</h1>' },
    };
    const w = mount(Product, { global: { plugins: [router], stubs } });
    await flushPromises();
    expect(w.get('h1').text()).toBe('首页');
    await router.push('/history');
    await w.findAll('button').find(button => button.text() === '恢复原记录')!.trigger('click');
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/courses/c/reading');
    expect(w.text()).toContain('课程 1 s');
    w.unmount();
    const fresh = await workspaceRouter('/courses/c/reading');
    const reopened = mount(Product, { global: { plugins: [fresh], stubs } });
    await flushPromises();
    expect(reopened.text()).toContain('课程 2 s2');
    await fresh.push('/courses/c/outline');
    await flushPromises();
    expect(reopened.text()).toContain('大纲 false');
    reopened.unmount();
    vi.unstubAllGlobals();
  });
  it('keeps unsaved inputs and existing settings reachable without generation', async () => {
    sessionStorage.clear();
    const router = await workspaceRouter();
    const w = mount(Product, { global: { plugins: [router], stubs: {
      LearningHome: { template: '<div><h1>学习</h1><input aria-label="未保存" /></div>' },
    } } });
    await flushPromises();
    const homeInput = () => w.get<HTMLInputElement>('input[aria-label="未保存"]');
    await homeInput().setValue('保留我的输入');
    await w.findAll('nav button').find(b => b.text() === '设置')!.trigger('click');
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/settings/models');
    const back = w.get('#settings-nav .settings-back');
    expect(back.text()).toBe('返回应用');
    await back.trigger('click');
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/');
    expect(w.find('#settings-nav').exists()).toBe(false);
    expect(homeInput().isVisible()).toBe(true);
    expect(homeInput().element.value).toBe('保留我的输入');
    w.unmount();
  });
  it('resolves an outline-only course at its explicit outline URL', async () => {
    const router = await workspaceRouter('/courses/outline-only');
    vi.stubGlobal('fetch', vi.fn(async (path: string) => path.startsWith('/api/om-course-jobs/') ? new Response(null, { status: 404 }) : Response.json({
      course_id: 'outline-only', original_goal: '只有大纲', course_kind: 'ai_draft', endorsement: 'unendorsed',
      head: {
        course_id: 'outline-only', version: 1, complete: false,
        scenes: [{ scene_id: 'waiting', title: '等待生成', scene_version_id: null }], node_links: [],
      },
    })));
    const w = mount(Product, { global: { plugins: [router], stubs: {
      LearningHome: true,
      CourseOutline: { template: '<h1>只有大纲</h1>' },
    } } });
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/courses/outline-only/outline');
    expect(w.text()).toContain('只有大纲');
    w.unmount();
    vi.unstubAllGlobals();
  });
});
