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
describe('workspace shell', () => {
  it('offers only implemented navigation, keyboard escape and page focus', async () => {
    const w = mount(Shell, { props: { page: 'learning' }, slots: { default: '<h1>学习</h1>' }, attachTo: document.body });
    expect(w.text()).not.toMatch(/题库|学习报告|RAG|辩论|原学习入口/);
    expect(w.findAll('[aria-label="设置"] button').map(button => button.text())).toEqual(['模型设置']);
    await w.setProps({ dynamic: true });
    expect(w.get('nav[aria-label="主导航"]').text()).toContain('原学习入口');
    await w.get('.mobile-menu').trigger('click');
    expect(w.get('.mobile-menu').attributes('aria-expanded')).toBe('true');
    await w.get('aside').trigger('keydown', { key: 'Escape' });
    expect(document.activeElement).toBe(w.get('.mobile-menu').element);
    await w.setProps({ page: 'catalog' }); await flushPromises();
    expect(document.activeElement).toBe(w.get('h1').element);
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
    const w = mount(Product, { global: { plugins: [await workspaceRouter()], stubs: { LearningHome: { template: '<div><h1>学习</h1><input aria-label="未保存" /></div>' }, CatalogPage: { template: '<div><h1>课程目录</h1><input aria-label="未保存" /></div>' }, ProviderSettings: { template: '<h1>连接设置</h1>' }, ModelPreferences: { template: '<h1>偏好</h1>' } } } });
    await flushPromises(); await w.get('input').setValue('保留我的输入');
    await w.findAll('nav button').find(b => b.text() === '模型设置')!.trigger('click');
    await flushPromises();
    await w.findAll('nav button').find(b => b.text() === '学习首页')!.trigger('click');
    expect((w.get('input').element as HTMLInputElement).value).toBe('保留我的输入');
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
