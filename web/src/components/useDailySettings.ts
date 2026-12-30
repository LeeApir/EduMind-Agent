import { computed, reactive, ref, shallowRef, watch, type Ref } from 'vue';
import { deleteConnection, listConnections, type Connection } from '../api/providers';
import { inherited, providerTimeout, purposes, settingsRequest, SettingsError,
  type Budget, type General, type Limit, type Model, type Permission, type Probe, type Provider, type Purpose,
  type DispatchScope, type Resource, type Routing, type Usage } from '../api/accountSettings';

type Identity = { owner: string; csrf?: string };
const errors: Record<string, string> = {
  SCOPE_STALE: '授权范围已变化，请重新读取并确认。',
  SCOPE_EXPIRED: '授权范围已过期，请重新读取并确认。',
  CONFIG_STALE: '连接配置已变化，请重新读取后操作。',
  RESOURCE_IN_USE: '该项目仍被引用，请先更改关联。',
  PRECONDITION_FAILED: '设置已变化，请重新读取后操作。',
  UNAUTHORIZED: '请重新登录后操作。',
};

const providerDraft = () => ({
  display_name: '', base_url: '', protocol: 'chat_completions', provider_type: 'openai_compatible', timeout_ms: providerTimeout.defaultMs as number | '',
});
const modelDraft = () => ({
  provider_id: '', model_id: '', display_name: '', context_limit: null as number | null,
  output_limit: null as number | null, capability_preferences: {} as Record<string, boolean>,
});
const cleanLimit = (value: number | null | '') => value === '' || value === null ? null : value;
const nowMonth = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit' }).format();

const permissionPriority = ['active', 'unknown', 'stale', 'revoked'] as const;
type PermissionStatus = typeof permissionPriority[number];

function permittedPurposeStatus(permission: Permission, purpose: Purpose): PermissionStatus {
  if (permission.state === 'revoked') return 'revoked';
  if (!Array.isArray(permission.disabled_purposes)) return 'unknown';
  if (permission.disabled_purposes.includes(purpose)) return 'revoked';
  if (Array.isArray(permission.stale_purposes)) return permission.stale_purposes.includes(purpose) ? 'stale' : 'active';
  if (permission.state === 'active') return 'active';
  // Older servers report stale only for an entire grant.
  const enabled = permission.purposes.filter(value => !permission.disabled_purposes.includes(value));
  return permission.state === 'stale' && enabled.length === 1 ? 'stale' : 'unknown';
}

export function useDailySettings(identity: Identity, section: Ref<string>, updated: (general?: General, paused?: boolean) => void) {
  const providers = ref<Provider[]>([]);
  const models = ref<Model[]>([]);
  const legacy = ref<Connection[]>([]);
  const selectedProvider = shallowRef<Resource<Provider>>();
  const selectedModel = shallowRef<Resource<Model>>();
  const routing = shallowRef<Resource<Routing>>();
  const general = shallowRef<Resource<General>>();
  const budget = shallowRef<Resource<Budget>>();
  const usage = shallowRef<Usage>();
  const permissions = ref<Permission[]>([]);
  const permissionsKnown = ref(false);
  const permissionsIncomplete = computed(() => permissions.value.some(
    record => !Array.isArray(record.purposes) || !record.purposes.length,
  ));
  const permissionRows = computed(() => (Object.keys(purposes) as Purpose[]).flatMap(purpose => {
    const records = permissions.value.filter(record => Array.isArray(record.purposes) && record.purposes.includes(purpose))
      .map(record => ({ record, status: permittedPurposeStatus(record, purpose) }));
    if (!records.length) return [];
    const status = permissionPriority.find(value => records.some(entry => entry.status === value))!;
    const target = records.find(entry => entry.status === 'active')
      ?? records.find(({ record, status }) => status !== 'revoked' && Array.isArray(record.disabled_purposes)
        && (record.state === 'active' || record.state === 'stale'));
    return [{ purpose, status: permissionsIncomplete.value && status !== 'active' ? 'unknown' as const : status,
      permissionId: target?.record.id }];
  }));

  const scopes = ref<DispatchScope[]>([]);
  const key = ref('');
  const probeModel = ref('');
  const provider = reactive(providerDraft());
  const model = reactive(modelDraft());
  const routeDraft = reactive<Routing>({ default_model_id: null, overrides: inherited() });
  const preferences = reactive<General>({ home_view: null, locale: null });
  const money = reactive<Limit>({ currency: 'CNY', reminder_amount_micros: null });
  const busy = ref(false);
  const error = ref('');
  const notice = ref('');
  const selectionLoading = ref(false);
  const state = ref<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  const usageKnown = ref(false);
  const month = ref(nowMonth());
  const receipt = ref<{ id: string; provider: string; state: string }>();
  const receiptKey = () => 'edumind:settings:probe:' + identity.owner;
  let loadedOwner = '';
  function restoreReceipt() {
    try {
      const stored = JSON.parse(sessionStorage.getItem(receiptKey()) ?? 'null');
      if (stored && ['id', 'provider', 'state'].every(field => typeof stored[field] === 'string')) return stored as NonNullable<typeof receipt.value>;
    } catch { /* Session storage is optional. */ }
  }
  function setReceipt(value: NonNullable<typeof receipt.value>) {
    receipt.value = value;
    try { sessionStorage.setItem(receiptKey(), JSON.stringify(value)); } catch { /* Session storage is optional. */ }
  }
  const choice = ref<Purpose>('classroom');
  let generation = 0;
  let selection = 0;
  let controller = new AbortController();

  function request<T>(path: string, method = 'GET', body?: unknown, etag?: string | null) {
    return settingsRequest<T>(path, { method, body, etag, csrf: identity.csrf, signal: controller.signal });
  }
  function fail(cause: unknown) {
    error.value = cause instanceof SettingsError
      ? errors[cause.code] ?? (cause.status === 412 ? errors.PRECONDITION_FAILED! : '设置服务暂时无法完成此操作。')
      : '设置服务暂时无法完成此操作。';
  }
  async function action(work: (current: () => boolean) => Promise<void>) {
    if (busy.value || !identity.owner || !identity.csrf) return;
    const epoch = generation;
    const tab = section.value;
    const current = () => epoch === generation;
    busy.value = true;
    error.value = notice.value = '';
    try { await work(current); }
    catch (cause) { if (current()) fail(cause); }
    finally {
      if (current()) {
        busy.value = false;
        if (section.value !== tab) error.value = notice.value = '';
      }
    }
  }
  const recordPath = (type: string, id: string) => '/' + type + '/' + encodeURIComponent(id);
  function resetProvider(values = providerDraft()) {
    selection++;
    selectionLoading.value = false;
    selectedProvider.value = undefined;
    Object.assign(provider, values);
    key.value = '';
    probeModel.value = '';
  }
  function resetModel(providerId = '') {
    selection++;
    selectionLoading.value = false;
    selectedModel.value = undefined;
    Object.assign(model, modelDraft(), { provider_id: providerId });
  }
  function applyRouting(value: Resource<Routing>) {
    routing.value = value;
    routeDraft.default_model_id = value.data.default_model_id;
    routeDraft.overrides = { ...inherited(), ...value.data.overrides };
    scopes.value = [];
  }
  function applyBudget(value: Resource<Budget>) {
    budget.value = value;
    readLimit();
    updated(undefined, value.data.paused);
  }
  function readLimit() {
    const limit = budget.value?.data.limits.find(item => item.currency === money.currency);
    money.reminder_amount_micros = limit?.reminder_amount_micros ?? null;
  }

  async function selectProvider(id: string) {
    resetProvider();
    const token = selection;
    selectionLoading.value = true;
    error.value = '';
    try {
      const result = await request<Provider>(recordPath('providers', id));
      if (token !== selection || result.data.id !== id) return;
      selectedProvider.value = result;
      Object.assign(provider, result.data);
    } catch (cause) { if (token === selection) fail(cause); }
    finally { if (token === selection) selectionLoading.value = false; }
  }
  async function selectModel(id: string) {
    resetModel();
    const token = selection;
    selectionLoading.value = true;
    error.value = '';
    try {
      const result = await request<Model>(recordPath('models', id));
      if (token !== selection || result.data.id !== id) return;
      selectedModel.value = result;
      Object.assign(model, result.data, { capability_preferences: { ...result.data.capability_preferences } });
    } catch (cause) { if (token === selection) fail(cause); }
    finally { if (token === selection) selectionLoading.value = false; }
  }

  async function reload() {
    const epoch = ++generation;
    selection++;
    controller.abort();
    controller = new AbortController();
    providers.value = []; models.value = []; legacy.value = []; permissions.value = []; scopes.value = [];
    routing.value = general.value = budget.value = undefined;
    routeDraft.default_model_id = null;
    routeDraft.overrides = inherited();
    Object.assign(preferences, { home_view: null, locale: null });
    usage.value = undefined; usageKnown.value = permissionsKnown.value = false;
    if (loadedOwner !== identity.owner) {
      loadedOwner = identity.owner;
      receipt.value = loadedOwner ? restoreReceipt() : undefined;
    }
    busy.value = false; error.value = notice.value = '';
    resetProvider(); resetModel();
    state.value = identity.owner ? 'loading' : 'idle';
    if (!identity.owner) return;
    const results = await Promise.allSettled([
      request<{ items: Provider[] }>('/providers'), request<{ items: Model[] }>('/models'),
      request<Routing>('/model-routing'), request<General>('/general'), request<Budget>('/budget'),
      listConnections(),
    ]);
    if (epoch !== generation) return;
    const [p, m, r, g, b, l] = results;
    if (p.status === 'fulfilled' && Array.isArray(p.value.data.items)) providers.value = p.value.data.items;
    if (m.status === 'fulfilled' && Array.isArray(m.value.data.items)) models.value = m.value.data.items;
    if (r.status === 'fulfilled') applyRouting(r.value);
    if (g.status === 'fulfilled') { general.value = g.value; Object.assign(preferences, g.value.data); updated(g.value.data); }
    if (b.status === 'fulfilled' && Array.isArray(b.value.data.limits)) applyBudget(b.value);
    if (l.status === 'fulfilled') legacy.value = l.value;
    state.value = p.status === 'fulfilled' && Array.isArray(p.value.data.items) ? 'ready' : 'failed';
    if (state.value === 'ready' && providers.value[0]) void selectProvider(providers.value[0].id);
    if (section.value === 'usage') {
      void readUsage();
      void readPermissions();
    }
  }

  let permissionsRead = 0;
  async function readPermissions() {
    const token = ++permissionsRead;
    const epoch = generation;
    const current = () => epoch === generation && token === permissionsRead;
    permissionsKnown.value = false;
    permissions.value = [];
    if (!identity.owner) return false;
    try {
      const { data } = await request<{ items: Permission[] }>('/dispatch-permissions');
      if (!current() || !Array.isArray(data.items)) return false;
      permissions.value = data.items;
      permissionsKnown.value = true;
      return true;
    } catch {
      return false;
    }
  }

  let usageRead = 0;
  async function readUsage() {
    const token = ++usageRead;
    const epoch = generation;
    usageKnown.value = false;
    usage.value = undefined;
    if (!identity.owner) return;
    try {
      const { data } = await request<Usage>('/usage?month=' + encodeURIComponent(month.value));
      if (epoch !== generation || token !== usageRead || data.month !== month.value) return;
      if (data.totals && Array.isArray(data.models) && Array.isArray(data.courses)
        && Array.isArray(data.days) && Array.isArray(data.estimates)) {
        usageKnown.value = true;
        usage.value = data;
      }
    } catch { /* Unavailable usage is separate from the permission list. */ }
  }

  const providerDirty = computed(() => {
    const saved = selectedProvider.value?.data;
    return !saved || provider.base_url !== saved.base_url || provider.protocol !== saved.protocol ||
      provider.provider_type !== saved.provider_type || Boolean(key.value);
  });
  const invalidProviderTimeout = computed(() => {
    const value = provider.timeout_ms;
    return value !== '' && (!Number.isInteger(value) || value < providerTimeout.minMs || value > providerTimeout.maxMs);
  });
  const canWrite = computed(() => state.value === 'ready' && Boolean(identity.csrf) && !busy.value && !selectionLoading.value);

  function saveProvider(revoke = false) {
    return action(async current => {
      const selected = selectedProvider.value;
      if (selected && !selected.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      if (!revoke && invalidProviderTimeout.value) {
        error.value = '连接超时须为 1000–120000 毫秒的整数。留空使用 10000 毫秒。';
        return;
      }
      const body = revoke ? { secret: null } : {
        display_name: provider.display_name, base_url: provider.base_url, protocol: provider.protocol,
        provider_type: provider.provider_type, timeout_ms: provider.timeout_ms === '' ? providerTimeout.defaultMs : provider.timeout_ms,
        ...(key.value ? { secret: { api_key: key.value } } : {}),
      };
      key.value = '';
      const saved = await request<Provider>(selected ? recordPath('providers', selected.data.id) : '/providers',
        selected ? 'PATCH' : 'POST', body, selected?.etag);
      if (!current()) return;
      if (!saved.data.id || (selected && saved.data.id !== selected.data.id) || !saved.etag)
        throw new SettingsError(502, 'INVALID_RESPONSE');
      providers.value = [...providers.value.filter(item => item.id !== saved.data.id), saved.data];
      selectedProvider.value = saved;
      Object.assign(provider, saved.data);
      notice.value = revoke ? '已撤销密钥。' : '已保存提供方。';
    });
  }
  function saveModel() {
    return action(async current => {
      const selected = selectedModel.value;
      if (selected && !selected.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      const { provider_id, model_id, display_name, context_limit, output_limit, capability_preferences } = model;
      const saved = await request<Model>(selected ? recordPath('models', selected.data.id) : '/models',
        selected ? 'PATCH' : 'POST',
        { provider_id, model_id, display_name, context_limit: cleanLimit(context_limit), output_limit: cleanLimit(output_limit), capability_preferences },
        selected?.etag);
      if (!current()) return;
      if (!saved.data.id || (selected && saved.data.id !== selected.data.id) || !saved.etag)
        throw new SettingsError(502, 'INVALID_RESPONSE');
      models.value = [...models.value.filter(item => item.id !== saved.data.id), saved.data];
      selectedModel.value = saved;
      notice.value = '已保存模型。';
    });
  }
  function remove(type: 'providers' | 'models') {
    return action(async current => {
      const selected = type === 'providers' ? selectedProvider.value : selectedModel.value;
      if (!selected?.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      const { id } = selected.data;
      await request(recordPath(type, id), 'DELETE', undefined, selected.etag);
      if (!current()) return;
      if (type === 'providers') { providers.value = providers.value.filter(item => item.id !== id); resetProvider(); }
      else { models.value = models.value.filter(item => item.id !== id); resetModel(); }
      notice.value = '已移除。';
    });
  }
  function saveRouting(defaultId = routeDraft.default_model_id) {
    return action(async current => {
      if (!routing.value?.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      const value = await request<Routing>('/model-routing', 'PUT',
        { default_model_id: defaultId, overrides: routeDraft.overrides }, routing.value.etag);
      if (current()) { applyRouting(value); notice.value = '已保存模型分配。'; }
    });
  }
  function saveGeneral() {
    return action(async current => {
      if (!general.value?.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      const value = await request<General>('/general', 'PATCH', { ...preferences }, general.value.etag);
      if (current()) { general.value = value; updated(value.data); notice.value = '已保存常规偏好。'; }
    });
  }
  function saveBudget(pause?: boolean) {
    return action(async current => {
      if (!budget.value?.etag) throw new SettingsError(412, 'PRECONDITION_FAILED');
      const value = await request<Budget>('/budget', 'PATCH', pause === undefined ? {
        limits: [{ ...money, reminder_amount_micros: cleanLimit(money.reminder_amount_micros) }],
      } : { paused: pause }, budget.value.etag);
      if (current()) { applyBudget(value); notice.value = '已保存费用设置。'; }
    });
  }

  async function probe(target: Provider, modelId: string) {
    if (receipt.value && !['succeeded', 'failed', 'rejected', 'cancelled'].includes(receipt.value.state)) return;
    return action(async current => {
      const id = crypto.randomUUID();
      setReceipt({ id, provider: target.id, state: 'checking' });
      try {
        const result = await request<Probe>(recordPath('providers', target.id) + '/test', 'POST', {
          operation_id: id, consent: { accepted: true, config_version: target.config_version, model_id: modelId, data_categories: ['probe'] },
        });
        if (current()) applyReceipt(result.data, id, target.id);
      } catch (cause) {
        if (current()) setReceipt({
          id, provider: target.id, state: cause instanceof SettingsError && [400, 401, 403, 404, 409, 412, 422].includes(cause.status) ? 'failed' : 'unknown',
        });
        throw cause;
      }
    });
  }
  function applyReceipt(result: Probe, id: string, target: string) {
    setReceipt({ id, provider: target, state: result.operation_id === id ? result.state : 'unknown' });
    if (result.operation_id === id && result.cost_state === 'price_unknown') notice.value = '费用未知，以服务商账单为准。';
  }
  function readReceipt() {
    return action(async current => {
      const previous = receipt.value;
      if (!previous) return;
      const result = await request<Probe>(recordPath('providers', previous.provider) + '/test/' + encodeURIComponent(previous.id));
      if (current()) applyReceipt(result.data, previous.id, previous.provider);
    });
  }
  function readScopes(all = false) {
    return action(async current => {
      scopes.value = [];
      const value = await request<{ scopes: DispatchScope[] }>('/dispatch-scopes' + (all ? '' : '?purposes=' + choice.value));
      if (current()) scopes.value = value.data.scopes;
    });
  }
  function authorize() {
    return action(async current => {
      const ids = scopes.value.flatMap(scope => scope.scope_id && scope.state === 'available' ? [scope.scope_id] : []);
      if (!ids.length || ids.length !== scopes.value.length) return;
      try {
        await request('/dispatch-permissions', 'POST', { accepted: true, scope_ids: ids });
        if (current()) { scopes.value = []; notice.value = '已保存学习外发授权。'; void readPermissions(); updated(); }
      } catch (cause) { if (current()) scopes.value = []; throw cause; }
    });
  }
  function withdraw(purpose: Purpose) {
    return action(async current => {
      const id = permissionRows.value.find(row => row.purpose === purpose)?.permissionId;
      if (!permissionsKnown.value || !id) return;
      const path = recordPath('dispatch-permissions', id);
      try {
        const detail = await request<Permission>(path);
        if (!current()) return;
        if (detail.data.id !== id || !detail.etag || !Array.isArray(detail.data.purposes)
          || !Array.isArray(detail.data.disabled_purposes) || !detail.data.purposes.includes(purpose)
          || !['active', 'stale'].includes(detail.data.state) || detail.data.disabled_purposes.includes(purpose))
          throw new SettingsError(412, 'PRECONDITION_FAILED');
        await request(path + '/purposes/' + encodeURIComponent(purpose), 'DELETE', undefined, detail.etag);
      } catch (cause) {
        if (current()) await readPermissions();
        throw cause;
      }
      if (!current()) return;
      updated();
      const verified = await readPermissions();
      if (!current()) return;
      const row = permissionRows.value.find(entry => entry.purpose === purpose);
      if (verified && row?.status === 'revoked') notice.value = '已撤回' + purposes[purpose] + '授权。';
      else if (verified && row?.status === 'active') error.value = purposes[purpose] + '仍有生效的授权。';
      else error.value = '暂时无法确认' + purposes[purpose] + '授权是否已关闭，请重新读取授权状态。';
    });
  }
  function revokeLegacy(item: Connection) {
    return action(async current => {
      if (!window.confirm('撤销原会话连接？')) return;
      await deleteConnection(item, identity.csrf!);
      if (current()) legacy.value = legacy.value.filter(entry => entry.id !== item.id);
    });
  }
  watch(() => identity.owner, reload, { immediate: true, flush: 'sync' });
  watch(section, value => {
    error.value = notice.value = '';
    if (value === 'usage') void readPermissions();
  });
  watch([month, section], () => {
    scopes.value = [];
    key.value = '';
    if (section.value === 'usage') void readUsage();
  });
  watch(() => money.currency, readLimit);
  watch(choice, () => { scopes.value = []; });
  function dispose() { generation++; selection++; controller.abort(); key.value = ''; }

  return {
    providers, models, legacy, selectedProvider, selectedModel, routing, general, budget, usage, usageKnown,
    permissionsKnown, permissionsIncomplete, permissionRows, readPermissions, scopes, key, probeModel, provider, model, routeDraft, preferences, money,
    busy, error, notice, state, month, receipt, choice, providerDirty, invalidProviderTimeout, canWrite, reload, selectProvider,
    selectModel, resetProvider, resetModel, saveProvider, saveModel, remove, saveRouting, saveGeneral,
    saveBudget, probe, readReceipt, readScopes, authorize, withdraw, revokeLegacy, dispose, purposes,
  };
}
