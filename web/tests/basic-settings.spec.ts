import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { purposes, type Permission, type Purpose } from '../src/api/accountSettings';
import BasicSettings from '../src/components/BasicSettings.vue';
import ProductApp from '../src/ProductApp.vue';
import { workspaceRouter } from './helpers/workspace-router';

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status });
}

afterEach(() => vi.unstubAllGlobals());

it('keeps the direct settings layout available during a session outage and only reads personal data after retry', async () => {
  let status = 503;
  const fetcher = vi.fn(async (url: string, init: RequestInit = {}) => {
    expect(init.method ?? 'GET').toBe('GET');
    if (url === '/api/runtime') return json({ mode: 'catalog_only' });
    if (url === '/api/auth/session') return status === 200
      ? json({ user: { id: 'reader', identifier: 'reader', is_guest: false }, csrf_token: 'fake' })
      : json({ code: 'UNAVAILABLE' }, status);
    if (url === '/api/providers/connections') return json({ items: [] });
    return json({}, 404);
  });
  vi.stubGlobal('fetch', fetcher);
  const router = await workspaceRouter('/settings/models');
  const view = mount(ProductApp, { global: { plugins: [router] } });
  try {
    await flushPromises();
    expect(view.get('.basic-settings h1').text()).toBe('提供方');
    expect(view.get('.basic-settings').text()).toContain('暂时无法核验账号');
    expect(view.get('.basic-settings input[type=password]').attributes('disabled')).toBeDefined();
    expect(fetcher.mock.calls.some(([url]) => url.startsWith('/api/providers'))).toBe(false);
    const settings = view.get('.basic-settings');
    expect(settings.findAll('.items .item').map(row => row.attributes('aria-label'))).toEqual(['DeepSeek', 'Kimi']);
    expect(settings.get('.editor h2').text()).toBe('DeepSeek');
    expect(settings.findAll('.editor .actions button:disabled')).toHaveLength(3);
    expect(settings.findAll('.items .mark img')).toHaveLength(2);
    await settings.get('.listbox input').setValue('OpenAI');
    await settings.get('.items .item').trigger('click');
    expect(settings.get('.editor h2').text()).toBe('OpenAI');
    expect(settings.get('input[type=password]').attributes('disabled')).toBeDefined();
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/runtime', '/api/auth/session']);
    const nav = view.get('nav[aria-label="设置分区"]');
    expect(nav.findAll('button')).toHaveLength(5);
    await view.get('#settings-nav input[type=search]').setValue('课堂');
    expect(nav.findAll('button')).toHaveLength(1);
    await nav.get('button').trigger('click');
    expect(view.get('.basic-settings h1').text()).toBe('后台任务模型');
    expect(view.findAll('.settings-tasks li')).toHaveLength(7);
    status = 200;
    await view.findAll('button').find(button => button.text() === '重新核验')!.trigger('click');
    await flushPromises();
    expect(fetcher.mock.calls.filter(([url]) => url === '/api/providers/connections')).toHaveLength(1);
    expect(view.get('.basic-settings h1').text()).toBe('后台任务模型');
  } finally {
    view.unmount();
  }
});

it('opens the old preference URL for an unauthenticated user without creating a visitor', async () => {
  const fetcher = vi.fn(async (url: string) => url === '/api/runtime'
    ? json({ mode: 'catalog_only' })
    : json({ code: 'UNAUTHORIZED' }, 401));
  vi.stubGlobal('fetch', fetcher);
  const router = await workspaceRouter('/settings/preferences');
  const view = mount(ProductApp, { global: { plugins: [router] } });
  try {
    await flushPromises();
    expect(view.get('.basic-settings h1').text()).toBe('后台任务模型');
    expect(view.get('.basic-settings').text()).toContain('登录后可查看本人已有的设置记录');
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/runtime', '/api/auth/session']);
  } finally {
    view.unmount();
  }
});

it('uses formal resources for default routing, a single probe, usage and authorization', async () => {
  sessionStorage.clear();
  const provider = {
    id: 'p', display_name: '固定提供方', base_url: 'https://fixture.invalid/v1',
    provider_type: 'openai_compatible', protocol: 'responses', config_version: 1, credential_state: 'configured',
  };
  const model = { id: 'm', provider_id: 'p', model_id: 'fixture-model', display_name: '固定模型', capability_preferences: {} };
  const totals = { total_calls: 2, total_tokens: 600, prompt_tokens: 400, completion_tokens: 200, estimated_calls: 0 };
  const writes: { path: string; body: Record<string, unknown> }[] = [];
  let receiptReads = 0;
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== 'GET') {
      expect(new Headers(init.headers).get('X-CSRF-Token')).toBe('csrf');
      const body = JSON.parse(String(init.body ?? '{}'));
      writes.push({ path: url, body });
      if (url === '/api/settings/providers/p/test') return json({}, 503);
      if (url === '/api/settings/model-routing') return json(body);
      if (url === '/api/settings/dispatch-permissions') return json({ id: 'permission', state: 'active' }, 201);
      if (url === '/api/settings/budget') return json({ paused: true, limits: body.limits ?? [] });
      throw new Error('Unexpected write');
    }
    if (url === '/api/runtime') return json({ mode: 'catalog_only' });
    if (url === '/api/auth/session') return json({ user: { id: 'formal-fixture', identifier: 'fixture', is_guest: false }, csrf_token: 'csrf' });
    if (url === '/api/providers/connections') return json({ items: [] });
    if (url === '/api/settings/providers') return json({ items: [provider] });
    if (url === '/api/settings/models') return json({ items: [model] });
    if (url === '/api/settings/providers/p') return new Response(JSON.stringify(provider), { headers: { ETag: '"p1"' } });
    if (url.startsWith('/api/settings/providers/p/test/')) {
      receiptReads++;
      return json({ operation_id: url.split('/').at(-1), state: 'succeeded', cost_state: 'price_unknown' });
    }
    if (url === '/api/settings/general') return new Response(JSON.stringify({ home_view: null, locale: null }), { headers: { ETag: '"g1"' } });
    if (url === '/api/settings/model-routing') return new Response(JSON.stringify({ default_model_id: null, overrides: {} }), { headers: { ETag: '"r1"' } });
    if (url === '/api/settings/budget') return new Response(JSON.stringify({ paused: false, limits: [] }), { headers: { ETag: '"b1"' } });
    if (url === '/api/settings/dispatch-permissions') return json({ items: [] });
    if (url === '/api/settings/dispatch-scopes?purposes=classroom') return json({ scopes: [{
      scope_id: 'scope', purpose: 'classroom', state: 'available', base_url: provider.base_url, model_id: model.model_id, data_categories: ['learning_goal'],
    }] });
    if (url.startsWith('/api/settings/usage?month=')) return json({
      month: url.split('=').at(-1), time_zone: 'Asia/Shanghai', totals, models: [{ ...totals, provider_id: 'p', model_id: model.model_id }],
      courses: [{ ...totals, course_id: 'banker', title: '银行家算法', purpose: 'classroom' }], days: [],
      estimates: [], unpriced_calls: 2,
    });
    return json({}, 404);
  });
  vi.stubGlobal('fetch', fetcher);
  const router = await workspaceRouter('/settings/models');
  const view = mount(ProductApp, { global: { plugins: [router] } });
  async function click(label: string) {
    await view.get('.basic-settings').findAll('button').find(button => button.text().trim() === label)!.trigger('click');
    await flushPromises();
  }
  try {
    await flushPromises();
    expect(writes).toEqual([]);
    await view.get('#settings-probe-model').setValue(model.model_id);
    await click('测试连接');
    expect(writes[0]).toMatchObject({ path: '/api/settings/providers/p/test', body: {
      consent: { model_id: model.model_id, data_categories: ['probe'], config_version: 1, accepted: true },
    } });
    expect(Object.keys(writes[0]!.body)).toEqual(['operation_id', 'consent']);
    expect(view.findAll('button').find(button => button.text().trim() === '测试连接')!.attributes('disabled')).toBeDefined();
    await router.push('/settings/preferences');
    await router.push('/settings/models');
    await flushPromises();
    await click('查看测试回执');
    expect(receiptReads).toBe(1);
    expect(view.get('.basic-settings').text()).toContain('费用未知，以服务商账单为准。');
    await click('后台任务模型');
    await view.get('select[aria-label="基础测验"]').setValue('m');
    await click('保存设置');
    expect(writes[1]?.body).toMatchObject({ overrides: { basic_quiz: 'm', classroom: null } });
    await click('用量统计');
    expect(view.get('nav[aria-label="设置分区"] button[aria-current="page"]').text()).toBe('用量统计');
    expect(view.get('.basic-settings').text()).not.toContain('已保存模型分配。');
    expect(view.get('.basic-settings').text()).toContain('银行家算法');
    expect(view.get('.basic-settings').text()).toContain('2 次请求费用未知');
    await click('查看授权范围');
    await click('确认学习外发授权');
    expect(writes[2]).toEqual({ path: '/api/settings/dispatch-permissions', body: { accepted: true, scope_ids: ['scope'] } });
    expect(fetcher.mock.calls.some(([url]) => url.includes('quote'))).toBe(false);
  } finally {
    view.unmount();
    sessionStorage.clear();
  }
});

it.each(['preset', 'custom', 'edit'] as const)('submits a valid connection timeout without opening advanced settings (%s)', async mode => {
  const writes: { method: string; timeout: number; etag: string | null }[] = [];
  const saved = { id: 'p', display_name: '本人连接', base_url: 'https://fixture.invalid/v1', provider_type: 'openai_compatible',
    protocol: 'responses', config_version: 1, credential_state: 'configured', timeout_ms: 20_000 };
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === 'POST' || init?.method === 'PATCH') {
      const { timeout_ms } = JSON.parse(String(init.body));
      writes.push({ method: init.method, timeout: timeout_ms, etag: new Headers(init.headers).get('If-Match') });
      return new Response(JSON.stringify({ ...saved, timeout_ms }), { headers: { ETag: '"provider-2"' } });
    }
    if (path === '/api/settings/providers/p') return new Response(JSON.stringify(saved), { headers: { ETag: '"provider-1"' } });
    return json({ items: path === '/api/settings/providers' && mode === 'edit' ? [saved] : [] });
  }));
  const view = mount(BasicSettings, { props: { owner: 'fixture', csrf: 'csrf', initial: 'providers', busy: false, error: false } });
  const button = (label: string) => view.findAll('button').find(item => item.text() === label)!;
  const timeout = () => view.get<HTMLInputElement>('#settings-timeout');
  try {
    await flushPromises();
    if (mode === 'preset') await view.get('button[aria-label="DeepSeek"]').trigger('click');
    if (mode === 'custom') await button('添加提供方').trigger('click');
    if (mode !== 'edit') {
      await view.get('#settings-name').setValue('测试连接');
      await view.get('#settings-url').setValue(saved.base_url);
      await view.get('#settings-key').setValue('fixture-only');
    } else {
      await view.get('#settings-name').setValue('已改名');
    }
    expect(timeout().element.value).toBe(mode === 'edit' ? '20000' : '10000');
    expect(view.get('.detail').attributes('open')).toBeUndefined();
    await button('保存设置').trigger('click');
    await flushPromises();
    expect(writes).toEqual([{
      method: mode === 'edit' ? 'PATCH' : 'POST', timeout: mode === 'edit' ? 20_000 : 10_000,
      etag: mode === 'edit' ? '"provider-1"' : null,
    }]);
    if (mode !== 'edit') return;
    for (const invalid of ['999', '120001', '1000.5']) {
      await timeout().setValue(invalid);
      expect(timeout().attributes('aria-invalid')).toBe('true');
      expect(view.get('#settings-timeout-help').text()).toContain('1000–120000 毫秒的整数');
      expect(button('保存设置').attributes('disabled')).toBeDefined();
    }
    expect(writes).toHaveLength(1);
    for (const value of ['', '1000', '120000']) {
      await timeout().setValue(value);
      await button('保存设置').trigger('click');
      await flushPromises();
    }
    expect(writes.map(write => write.timeout)).toEqual([20_000, 10_000, 1000, 120_000]);
  } finally {
    view.unmount();
  }
});

it.each(['verified', 'still-active', 'unavailable'] as const)(
  'aggregates overlapping grants and verifies withdrawal against the account read-back (%s)', async outcome => {
    const all = Object.keys(purposes) as Purpose[];
    const older: Permission = { id: 'older', state: 'stale', purposes: all, disabled_purposes: [], stale_purposes: ['handout'] };
    const records = [older];
    const root = '/api/settings/dispatch-permissions';
    const expectedPath = root + '/batch/purposes/classroom';
    const writes: { path: string; body?: unknown; etag: string | null }[] = [];
    let revision = 1;
    let conflict = outcome === 'verified';
    let updated = false;
    let failRead = false;
    vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
      if (path === '/api/settings/dispatch-scopes') return json({ scopes: all.map(purpose => ({
        purpose, state: 'available', scope_id: 'scope-' + purpose,
        base_url: 'https://fixture.invalid', model_id: 'fixture', data_categories: ['learning_goal'],
      })) });
      if (init?.method === 'POST') {
        expect(path).toBe(root);
        writes.push({ path, body: JSON.parse(String(init.body)), etag: new Headers(init.headers).get('If-Match') });
        const record: Permission = { id: 'batch', state: 'active', purposes: all, disabled_purposes: [], stale_purposes: [] };
        records.unshift(record);
        return json(record, 201);
      }
      if (init?.method === 'DELETE') {
        const etag = new Headers(init.headers).get('If-Match');
        writes.push({ path, etag });
        expect(path).toBe(expectedPath);
        expect(etag).toBe('"permission-' + revision + '"');
        revision++;
        if (conflict) {
          conflict = false;
          return json({ code: 'VERSION_CONFLICT' }, 412);
        }
        records[0]!.disabled_purposes.push('classroom');
        if (outcome !== 'still-active') older.disabled_purposes.push('classroom');
        updated = true;
        failRead = outcome === 'unavailable';
        return new Response(null, { status: 204 });
      }
      if (path === root) {
        if (failRead) return json({}, 503);
        return json({ items: records });
      }
      if (path === root + '/batch') return new Response(JSON.stringify(records[0]), {
        headers: { ETag: '"permission-' + revision + '"' },
      });
      return json({ items: [] });
    }));
    const open = async () => {
      const view = mount(BasicSettings, { props: { owner: 'fixture', csrf: 'csrf', initial: 'providers', busy: false, error: false } });
      await flushPromises();
      const click = async (label: string) => {
        await view.findAll('button').find(button => button.text() === label)!.trigger('click');
        await flushPromises();
      };
      await click('用量统计');
      return { view, click };
    };
    const { view, click } = await open();
    try {
      expect(view.text()).toContain('课堂生成 · 生效中');
      expect(view.text()).toContain('课程讲义 · 需重新确认');
      expect(view.text()).toContain('基础测验 · 生效中');
      await click('查看全部七项');
      await click('确认学习外发授权');
      expect(writes).toEqual([{ path: root, body: { accepted: true, scope_ids: all.map(item => 'scope-' + item) }, etag: null }]);
      expect(view.findAll('button').filter(button => button.text() === '撤回课堂生成授权')).toHaveLength(1);
      expect(view.text()).toContain('课程讲义 · 生效中');

      if (outcome === 'verified') {
        await click('撤回课堂生成授权');
        expect(updated).toBe(false);
        expect(view.text()).toContain('设置已变化，请重新读取后操作。');
      }
      await click('撤回课堂生成授权');
      expect(updated).toBe(true);
      expect(writes.slice(1)).toEqual((outcome === 'verified' ? [1, 2] : [1]).map(version => ({
        path: expectedPath, etag: '"permission-' + version + '"',
      })));
      if (outcome === 'verified') {
        expect(view.text()).toContain('已撤回课堂生成授权。');
        expect(view.text()).toContain('课堂生成 · 已撤回');
        expect(view.text()).toContain('AI 学习评价 · 生效中');
      } else {
        expect(view.text()).not.toContain('已撤回课堂生成授权。');
        expect(view.text()).toContain(outcome === 'still-active' ? '课堂生成仍有生效的授权' : '暂时无法确认课堂生成授权是否已关闭');
        if (outcome === 'unavailable') {
          expect(view.text()).not.toContain('课堂生成 · 已撤回');
          failRead = false;
          await click('重新读取授权状态');
          expect(view.text()).toContain('课堂生成 · 已撤回');
        }
      }
    } finally {
      view.unmount();
    }
    const reopened = await open();
    try {
      expect(reopened.view.text()).toContain(outcome === 'still-active' ? '课堂生成 · 生效中' : '课堂生成 · 已撤回');
      expect(reopened.view.text()).toContain('课程讲义 · 生效中');
      expect(reopened.view.text()).toContain('基础测验 · 生效中');
      expect(writes).toHaveLength(outcome === 'verified' ? 3 : 2);
    } finally {
      reopened.view.unmount();
    }
  },
);

it('treats a mixed stale grant from an older server as unverified without hiding a proven active grant', async () => {
  const root = '/api/settings/dispatch-permissions';
  vi.stubGlobal('fetch', vi.fn(async (path: string) => json({ items: path === root ? [
    { id: 'old-group', state: 'stale', purposes: ['classroom', 'handout', 'basic_quiz'], disabled_purposes: [] },
    { id: 'active', state: 'active', purposes: ['classroom'], disabled_purposes: [] },
    { id: 'disabled', state: 'stale', purposes: ['basic_quiz'], disabled_purposes: ['basic_quiz'], stale_purposes: ['basic_quiz'] },
  ] : [] })));
  const view = mount(BasicSettings, { props: { owner: 'fixture', csrf: 'csrf', initial: 'providers', busy: false, error: false } });
  try {
    await flushPromises();
    await view.findAll('button').find(button => button.text() === '用量统计')!.trigger('click');
    await flushPromises();
    expect(view.text()).toContain('课堂生成 · 生效中');
    expect(view.text()).toContain('课程讲义 · 状态未核实');
    expect(view.text()).toContain('基础测验 · 状态未核实');
    expect(view.text()).not.toContain('基础测验 · 已撤回');
  } finally {
    view.unmount();
  }
});
