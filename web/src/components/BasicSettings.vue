<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { useDailySettings } from './useDailySettings';
import { inherited, providerTimeout, purposes, type General, type Purpose } from '../api/accountSettings';

import EduMindMark from './EduMindMark.vue';
import Icon from './SettingsIcon.vue';
import deepseek from '../assets/settings/deepseek-color.svg';
import kimi from '../assets/settings/moonshot.svg';
import openai from '../assets/settings/openai.svg';
import qwen from '../assets/settings/qwen-color.svg';

const props = defineProps<{
  initial: 'providers' | 'tasks'; owner: string; csrf?: string; busy: boolean; error: boolean;
}>();
const emit = defineEmits<{ close: []; retry: []; login: []; updated: [general?: General, paused?: boolean] }>();

const sections = [
  { id: 'general', label: '常规', group: '个人', icon: 'sliders', search: '首页 语言', description: '调整学习首页和日常使用偏好。' },
  { id: 'usage', label: '用量统计', group: '个人', icon: 'stats', search: '费用 预算 提醒', description: '查看 Token 用量、学习活动和费用估算。' },
  { id: 'providers', label: '提供方', group: '模型与服务', icon: 'key', search: '连接 密钥 Base URL', description: '配置服务地址与 API Key，供多个语言模型共用。' },
  { id: 'models', label: '语言模型', group: '模型与服务', icon: 'brain', search: '模型 ID', description: '管理语言模型、上下文窗口、模型能力与连接测试。' },
  { id: 'tasks', label: '后台任务模型', group: '模型与服务', icon: 'tasks', search: '分配 课堂 测验', description: '为不同学习任务选择模型。未单独设置的任务跟随默认模型。' },
] as const;
type Section = typeof sections[number]['id'];
const presets = [
  { id: 'deepseek', name: 'DeepSeek', url: 'https://api.deepseek.com', logo: deepseek, protocol: 'OpenAI 兼容 · Responses' },
  { id: 'kimi', name: 'Kimi', url: 'https://api.moonshot.cn/v1', logo: kimi, protocol: 'OpenAI 兼容 · Chat Completions' },
  { id: 'openai', name: 'OpenAI', url: 'https://api.openai.com/v1', logo: openai, protocol: 'OpenAI 兼容 · Chat Completions' },
  { id: 'qwen', name: '通义千问', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', logo: qwen, protocol: 'OpenAI 兼容 · Chat Completions' },
  { id: 'custom', name: '自定义', url: '', logo: '', protocol: '尚未指定' },
];
const examples = [
  { provider: 'deepseek', name: 'DeepSeek Flash', id: 'deepseek-flash' },
  { provider: 'kimi', name: 'Kimi K2.6', id: 'kimi-k2.6' },
];
const section = ref<Section>(props.initial);
const query = ref('');
const providerQuery = ref('');
const drawer = ref(false);
const menu = ref<HTMLButtonElement>();
const heading = ref<HTMLElement>();
const nav = ref<HTMLElement>();
const preset = ref(presets[0]!.id);
const active = computed(() => sections.find(item => item.id === section.value)!);
const daily = reactive(useDailySettings(props, section, (general, paused) => emit('updated', general, paused)));
onBeforeUnmount(daily.dispose);
const filtered = computed(() => sections.filter(item =>
  ([item.label, item.group, item.description, item.search].join(' ')).toLowerCase().includes(query.value.trim().toLowerCase())));
const isProvider = computed(() => section.value === 'providers');
const selected = computed(() => daily.selectedProvider?.data);
const selectedModel = computed(() => daily.selectedModel?.data);
const sample = computed(() => presets.find(item => item.id === preset.value)!);
const example = computed(() => examples.find(item => item.provider === preset.value));
const sourceName = computed(() => selected.value?.display_name ?? sample.value.name);
const title = computed(() => isProvider.value ? daily.provider.display_name || sample.value.name
  : daily.model.display_name || example.value?.name || '新模型');
const searchLabel = computed(() => isProvider.value ? '搜索提供方' : '搜索模型或提供方');
const rows = computed(() => {
  const personal = isProvider.value
    ? daily.providers.map(item => ({ id: item.id, label: item.display_name, detail: '本人连接', search: item.base_url, logo: '' }))
    : daily.models.map(item => ({ id: item.id, label: item.display_name, detail: item.model_id, search: '', logo: '' }));
  const shown = providerQuery.value.trim() ? presets
    : presets.filter(item => item.id === preset.value || examples.some(m => m.provider === item.id));
  const defaults = isProvider.value
    ? shown.map(item => ({ id: item.id, label: item.name, detail: '静态预设', search: item.url, logo: item.logo }))
    : daily.state === 'ready' ? [] : examples.map(item => ({ id: item.provider, label: item.name, detail: item.id + ' · 示例', search: '', logo: '' }));
  return [
    ...personal.map(item => ({ ...item, personal: true, active: item.id === (isProvider.value ? selected.value?.id : selectedModel.value?.id) })),
    ...defaults.map(item => ({ ...item, personal: false, active: !selected.value && item.id === preset.value })),
  ].filter(item => [item.label, item.detail, item.search].join(' ').toLowerCase().includes(providerQuery.value.trim().toLowerCase()));
});
const probePending = computed(() => Boolean(daily.receipt && !['succeeded', 'failed', 'rejected', 'cancelled'].includes(daily.receipt.state)));
const credentialState: Record<string,string> = { present: '已配置密钥', configured: '已配置密钥', missing: '未配置密钥', expired: '已到期', revoked: '已撤销' };
const canProbe = computed(() => daily.canWrite && !probePending.value && (isProvider.value
  ? Boolean(selected.value && !daily.providerDirty && daily.probeModel.trim())
  : Boolean(selectedModel.value && daily.model.provider_id === selectedModel.value.provider_id &&
    daily.model.model_id === selectedModel.value.model_id)));
function runProbe() {
  const target = isProvider.value ? selected.value : daily.providers.find(item => item.id === selectedModel.value?.provider_id);
  if (target && canProbe.value) void daily.probe(target, (isProvider.value ? daily.probeModel : daily.model.model_id).trim());
}
function pick(id: string, personal: boolean) {
  if (daily.busy) return;
  if (personal) {
    if (isProvider.value) void daily.selectProvider(id);
    else void daily.selectModel(id);
    return;
  }
  preset.value = id;
  if (isProvider.value) {
    daily.resetProvider({
      display_name: sample.value.name, base_url: sample.value.url, timeout_ms: providerTimeout.defaultMs,
      protocol: id === 'deepseek' ? 'responses' : 'chat_completions', provider_type: 'openai_compatible',
    });
  }
}
function addItem() {
  if (isProvider.value) pick('custom', false);
  else daily.resetModel(selected.value?.id ?? daily.providers[0]?.id);
}
const routeStates: Record<string, string> = {
  not_configured: '尚未配置默认模型', credential_missing: '尚无密钥',
  capability_unverified: '所需能力未核验', capability_unavailable: '缺少所需能力',
  authorization_required: '待确认学习外发授权', paused: '已暂停新生成',
};
const permissionStates = {
  active: '生效中', stale: '需重新确认', revoked: '已撤回', unknown: '状态未核实',
};
const reminderHits = computed(() => daily.usage?.estimates.filter(estimate =>
  (daily.budget?.data.limits ?? []).some(limit => limit.currency === estimate.currency &&
    limit.reminder_amount_micros != null && estimate.estimated_cost_micros >= limit.reminder_amount_micros)) ?? []);
const reminder = computed({
  get: () => daily.money.reminder_amount_micros == null ? '' : String(daily.money.reminder_amount_micros / 1_000_000),
  set: (value: string) => { daily.money.reminder_amount_micros = value === '' ? null : Math.round(Number(value) * 1_000_000); },
});
function showAmount(amount: number | null | undefined, currency: string | null) {
  if (amount == null || !currency) return '费用未知';
  return (amount / 1_000_000).toLocaleString('zh-CN', { maximumFractionDigits: 6 }) + ' ' + currency;
}
const heatmap = computed(() => {
  const year = Number(daily.month.slice(0, 4));
  if (!daily.usage || year < 1900 || year > 9999) return [];
  const counts = new Map(daily.usage.days.map(day => [day.date, day]));
  const start = new Date(Date.UTC(year, 0, 1));
  const end = Date.UTC(year + 1, 0, 1);
  const peak = Math.max(1, ...daily.usage.days.map(day => day.total_tokens));
  const cells = [];
  for (let day = start.getTime(); day < end; day += 86400000) {
    const date = new Date(day).toISOString().slice(0, 10);
    const record = counts.get(date);
    const total = record?.total_tokens;
    cells.push({ date, total, calls: record?.total_calls, level: total ? Math.ceil(total / peak * 4) : 0 });
  }
  return cells;
});
const activityDay = ref<string>();
const dayDetail = computed(() => heatmap.value.find(day => day.date === activityDay.value));
const capabilityOptions = { structured_output: '结构化输出', tool_calling: '工具调用', vision: '视觉理解', reasoning: '深度思考' };
watch(() => props.initial, value => { void choose(value); });
watch(section, () => { providerQuery.value = ''; });
watch(() => props.owner, () => { preset.value = presets[0]!.id; });
async function choose(tab: Section) {
  section.value = tab;
  query.value = '';
  drawer.value = false;
  await nextTick();
  heading.value?.focus();
  heading.value?.scrollIntoView?.({ block: 'nearest' });
}
const desktop = window.matchMedia?.('(min-width:881px)');
desktop?.addEventListener?.('change', closeDrawer);
onBeforeUnmount(() => desktop?.removeEventListener?.('change', closeDrawer));

async function toggleDrawer() {
  drawer.value = !drawer.value;
  await nextTick();
  if (drawer.value) nav.value?.querySelector('input')?.focus();
}
function closeDrawer() {
  if (!drawer.value) return;
  drawer.value = false;
  void nextTick(() => menu.value?.focus());
}
</script>

<template>
  <div
    class="basic-settings"
    :class="{ open: drawer }"
    @keydown.esc="closeDrawer"
  >
    <div
      id="shade"
      aria-hidden="true"
      @click="closeDrawer"
    />
    <aside
      id="settings-nav"
      ref="nav"
      aria-label="设置导航"
    >
      <button
        type="button"
        class="back settings-back"
        @click="emit('close')"
      >
        <Icon name="back" />返回应用
      </button>
      <div class="filter">
        <div class="find">
          <Icon name="search" />
          <input
            v-model="query"
            type="search"
            aria-label="搜索设置"
            placeholder="搜索设置"
          >
        </div>
      </div>
      <nav aria-label="设置分区">
        <template
          v-for="group in ['个人', '模型与服务']"
          :key="group"
        >
          <h3 v-if="filtered.some(item => item.group === group)">
            {{ group }}
          </h3>
          <button
            v-for="item in filtered.filter(entry => entry.group === group)"
            :key="item.id"
            type="button"
            :aria-current="section === item.id ? 'page' : undefined"
            :class="{ active: section === item.id }"
            @click="choose(item.id)"
          >
            <Icon :name="item.icon" />{{ item.label }}
          </button>
        </template>
        <p
          v-if="!filtered.length"
          class="blank"
        >
          没有匹配的设置
        </p>
      </nav>
      <div class="foot">
        <div class="row brand">
          <EduMindMark /><div>Edu<span>Mind</span></div>
        </div>
        <div
          v-if="!owner"
          role="status"
        >
          <small>{{ busy ? '正在核验账号。' : error ? '暂时无法核验账号 · 只读' : '登录后可查看本人已有的设置记录。' }}</small>
          <button
            v-if="!busy"
            type="button"
            @click="closeDrawer(); emit('retry')"
          >
            <Icon name="reset" />重新核验
          </button>
          <button
            v-if="!busy && !error"
            type="button"
            @click="closeDrawer(); emit('login')"
          >
            登录 / 注册
          </button>
        </div>
        <div
          v-else
          role="status"
        >
          <small>{{ daily.state === 'loading' ? '正在读取本人连接。' : daily.state === 'failed' ? '本人连接暂时无法读取。' : '个人设置' }}</small>
          <button
            v-if="daily.state === 'failed'"
            type="button"
            @click="daily.reload"
          >
            <Icon name="reset" />重新读取连接
          </button>
        </div>
      </div>
    </aside>

    <div
      class="settings-main"
      :inert="drawer"
    >
      <div class="wrap">
        <header>
          <div class="row">
            <button
              ref="menu"
              type="button"
              class="mobile drawer"
              aria-label="设置菜单"
              aria-controls="settings-nav"
              :aria-expanded="drawer"
              @click="toggleDrawer"
            >
              <Icon name="menu" />
            </button>
            <h1
              ref="heading"
              tabindex="-1"
            >
              {{ active.label }}
            </h1>
          </div>
          <p>{{ active.description }}</p>
        </header>
        <p v-if="daily.error" role="alert">{{ daily.error }}</p>
        <p v-if="daily.notice" role="status">{{ daily.notice }}</p>
        <div
          v-if="isProvider || section === 'models'"
          class="columns"
        >
          <div class="listbox">
            <button
              type="button"
              class="btn add"
              :disabled="!daily.canWrite"
              @click="addItem"
            >
              <Icon name="plus" />{{ isProvider ? '添加提供方' : '添加模型' }}
            </button>
            <div class="find">
              <Icon name="search" />
              <input
                v-model="providerQuery"
                type="search"
                :aria-label="searchLabel"
                :placeholder="searchLabel"
              >
            </div>
            <div
              class="items"
              :aria-label="isProvider ? '提供方列表' : '语言模型列表'"
              role="group"
            >
              <button
                v-for="row in rows"
                :key="(row.personal ? 'local:' : 'preset:') + row.id"
                type="button"
                class="item"
                :class="{ selected: row.active }"
                :aria-pressed="row.active"
                :aria-label="row.label"
                @click="pick(row.id, row.personal)"
              >
                <span class="mark">
                  <img
                    v-if="row.logo"
                    :src="row.logo"
                    alt=""
                  >
                  <Icon
                    v-else
                    :name="isProvider ? 'cloud' : 'bot'"
                  />
                </span>
                <span class="grow"><span class="title">{{ row.label }}</span><small>{{ row.detail }}</small></span>
                <span
                  v-if="isProvider"
                  class="dot off"
                  aria-hidden="true"
                />
              </button>
              <div
                v-if="!rows.length"
                class="blank"
              >
                未找到匹配项
              </div>
            </div>
          </div>
          <div>
            <section class="editor">
              <div class="editorHead">
                <div class="name">
                  <span class="mark"><img v-if="isProvider && !selected && sample.logo" :src="sample.logo" alt=""><Icon v-else :name="isProvider ? 'cloud' : 'bot'" /></span>
                  <div><h2>{{ title }}</h2><p>{{ isProvider ? '提供方连接' : '语言模型' }}</p></div>
                </div>
                <small v-if="isProvider">{{ selected ? credentialState[selected.credential_state] || '密钥状态未知' : '静态预设或新连接' }}</small>
                <button v-else type="button" class="link" :disabled="!daily.canWrite || !selectedModel || !daily.routing?.etag"
                  @click="daily.saveRouting(selectedModel?.id)">设为默认</button>
              </div>
              <div v-if="isProvider" class="fields">
                <div><label for="settings-name">提供方名称</label><input id="settings-name" :value="daily.provider.display_name || (!daily.canWrite ? sample.name : '')" :disabled="!daily.canWrite" @input="daily.provider.display_name = ($event.target as HTMLInputElement).value"></div>
                <div><label for="settings-url">API 地址（Base URL）</label><input id="settings-url" type="url" :value="daily.provider.base_url || (!daily.canWrite ? sample.url : '')"
                  :disabled="!daily.canWrite" @input="daily.provider.base_url = ($event.target as HTMLInputElement).value"></div>
                <div>
                  <label for="settings-key">API Key</label>
                  <div class="secret"><input id="settings-key" v-model="daily.key" type="password" autocomplete="new-password" :disabled="!daily.canWrite" placeholder="填写提供方的 API Key"></div>
                  <div class="hint row"><Icon name="shield" />{{ daily.state === 'ready' ? '保存后仅显示密钥状态。换址需重新提供密钥。' : '当前为只读设置，无法输入密钥。' }}</div>
                  <button v-if="selected" type="button" class="link" :disabled="!daily.canWrite || !daily.selectedProvider?.etag" @click="daily.saveProvider(true)">撤销 API Key</button>
                </div>
                <div><label for="settings-protocol">接口协议</label><div class="select">
                  <select id="settings-protocol" v-model="daily.provider.protocol" :disabled="!daily.canWrite">
                    <option value="chat_completions">OpenAI 兼容 · Chat Completions</option>
                    <option value="responses">OpenAI 兼容 · Responses</option>
                  </select><Icon name="down" />
                </div></div>
                <details class="detail">
                  <summary><Icon name="next" />高级连接设置</summary>
                  <label for="settings-timeout">连接超时（毫秒）</label>
                  <input
                    id="settings-timeout"
                    v-model.number="daily.provider.timeout_ms"
                    type="number"
                    :min="providerTimeout.minMs"
                    :max="providerTimeout.maxMs"
                    step="1"
                    :placeholder="String(providerTimeout.defaultMs)"
                    aria-describedby="settings-timeout-help"
                    :aria-invalid="daily.invalidProviderTimeout || undefined"
                    :disabled="!daily.canWrite"
                  >
                  <p id="settings-timeout-help" class="hint">
                    {{ daily.invalidProviderTimeout ? '请输入 1000–120000 毫秒的整数。' : '留空使用 10000 毫秒（10 秒）。' }}
                  </p>
                </details>
                <div v-if="selected"><label for="settings-probe-model">测试模型 ID</label><input id="settings-probe-model" v-model="daily.probeModel" :disabled="!daily.canWrite"></div>
              </div>
              <div v-else class="fields">
                <div><label for="settings-source">提供方</label><div class="select"><select id="settings-source" v-model="daily.model.provider_id" :disabled="!daily.canWrite">
                  <option value="">请选择</option><option v-for="item in daily.providers" :key="item.id" :value="item.id">{{ item.display_name }}</option>
                </select><Icon name="down" /></div></div>
                <div><label for="settings-mid">模型 ID</label><input id="settings-mid" :value="daily.model.model_id || (!daily.canWrite ? example?.id : '')" :disabled="!daily.canWrite" @input="daily.model.model_id = ($event.target as HTMLInputElement).value"></div>
                <div><label for="settings-display">显示名称</label><input id="settings-display" v-model="daily.model.display_name" :disabled="!daily.canWrite"></div>
                <div class="stack">
                  <div><label for="settings-ctx">上下文窗口（tokens）</label><input id="settings-ctx" v-model.number="daily.model.context_limit" type="number" min="1" :disabled="!daily.canWrite"></div>
                  <div><label for="settings-output">最大输出（tokens）</label><input id="settings-output" v-model.number="daily.model.output_limit" type="number" min="1" :disabled="!daily.canWrite"></div>
                </div>
                <details class="detail">
                  <summary><Icon name="next" />模型能力</summary>
                  <div class="stack">
                    <label v-for="(label, key) in capabilityOptions" :key="key">{{ label }}
                      <select :aria-label="label" :value="daily.model.capability_preferences[key] === false ? 'disabled' : ''" :disabled="!daily.canWrite"
                        @change="($event.target as HTMLSelectElement).value ? daily.model.capability_preferences[key] = false : delete daily.model.capability_preferences[key]">
                        <option value="">按核验能力</option><option value="disabled">禁用</option>
                      </select>
                    </label>
                  </div>
                </details>
              </div>
              <div class="actions">
                <button type="button" class="red push" :disabled="!daily.canWrite || !(isProvider ? daily.selectedProvider?.etag : daily.selectedModel?.etag)"
                  @click="daily.remove(isProvider ? 'providers' : 'models')">{{ isProvider ? '移除提供方' : '移除模型' }}</button>
                <button type="button" class="btn" :disabled="!canProbe" @click="runProbe"><Icon name="plug" />测试连接</button>
                <button type="button" class="btn save"
                  :disabled="!daily.canWrite || (isProvider ? daily.invalidProviderTimeout || !daily.provider.base_url || !daily.provider.display_name || Boolean(selected && !daily.selectedProvider?.etag) : !daily.model.provider_id || !daily.model.model_id || !daily.model.display_name || Boolean(selectedModel && !daily.selectedModel?.etag))"
                  @click="isProvider ? daily.saveProvider() : daily.saveModel()">保存设置</button>
              </div>
              <p class="hint">测试可能计费。费用未知时，以服务商账单为准。测试只发送固定内容。</p>
              <div v-if="daily.receipt" role="status" class="hint">
                {{ daily.receipt.state === 'succeeded' ? '连接测试通过。' : probePending ? '测试结果待核实。' : '连接测试未通过。' }}
                <button v-if="probePending" type="button" class="link" :disabled="daily.busy" @click="daily.readReceipt">查看测试回执</button>
              </div>
            </section>
            <div v-if="isProvider" class="spread assoc">
              <h3>{{ selected ? '关联模型' : '模型示例' }}</h3>
              <button type="button" class="link" @click="choose('models')">查看语言模型<Icon name="next" /></button>
            </div>
            <div v-if="isProvider && daily.legacy.length" class="assoc">
              <h3>原会话连接</h3>
              <div v-for="item in daily.legacy" :key="item.id" class="entry">
                <span>{{ item.display_name }}</span><button class="link" type="button" :disabled="daily.busy" @click="daily.revokeLegacy(item)">撤销原连接</button>
              </div>
            </div>
          </div>
        </div>
        <div
          v-else
          class="simple"
        >
          <template v-if="section === 'usage'">
            <div class="callout usage-note">
              <label>统计月份 <input v-model="daily.month" type="month" :disabled="!owner"></label>
              <p>{{ daily.usageKnown ? '按北京时间统计，以服务商账单为准。' : '暂未读取到用量。' }}</p>
            </div>
            <template v-if="daily.usage">
              <div class="entry">
                <div><h3>总 Token</h3><b>{{ daily.usage.totals.total_tokens.toLocaleString() }}</b></div>
                <div><h3>输入 Token</h3><b>{{ daily.usage.totals.prompt_tokens.toLocaleString() }}</b></div>
                <div><h3>输出 Token</h3><b>{{ daily.usage.totals.completion_tokens.toLocaleString() }}</b></div>
                <div><h3>请求</h3><b>{{ daily.usage.totals.total_calls.toLocaleString() }}</b></div>
              </div>
              <section class="editor usage-activity">
                <h3>年度活动</h3>
                <label>查看每日用量
                  <input v-model="activityDay" type="date" :min="daily.month.slice(0,4) + '-01-01'" :max="daily.month.slice(0,4) + '-12-31'">
                </label>
                <p v-if="dayDetail">{{ dayDetail.date }} · {{ dayDetail.total == null ? '暂无该日用量记录' : dayDetail.total + ' Token · ' + dayDetail.calls + ' 次请求' }}</p>
                <div class="usage-heatmap-scroll">
                  <div class="usage-heatmap" aria-hidden="true">
                    <button v-for="day in heatmap" :key="day.date" type="button" tabindex="-1" :data-level="day.level"
                      :title="day.date + ' · ' + (day.total == null ? '暂无记录' : day.total + ' Token')" @click="activityDay = day.date" />
                  </div>
                </div>
              </section>
              <section class="editor">
                <h3>分模型用量</h3>
                <div v-for="row in daily.usage.models" :key="row.provider_id + ':' + row.model_id" class="entry">
                  <div><b>{{ row.model_id }}</b><p>{{ daily.providers.find(item => item.id === row.provider_id)?.display_name ?? row.provider_id }}</p></div>
                  <span>{{ row.total_tokens.toLocaleString() }} Token · {{ row.total_calls }} 次</span>
                </div>
                <p v-if="!daily.usage.models.length">本月暂无模型用量。</p>
              </section>
              <section class="editor">
                <h3>分课程与用途</h3>
                <div v-for="row in daily.usage.courses" :key="row.course_id + ':' + row.purpose" class="entry">
                  <div><b>{{ row.title }}</b><p>{{ daily.purposes[row.purpose] || row.purpose }}</p></div>
                  <span>{{ row.total_tokens.toLocaleString() }} Token · {{ row.total_calls }} 次</span>
                </div>
                <p v-if="!daily.usage.courses.length">本月暂无课程用量。</p>
              </section>
              <section class="editor">
                <h3>费用估算</h3>
                <p v-for="estimate in daily.usage.estimates" :key="estimate.currency">{{ showAmount(estimate.estimated_cost_micros, estimate.currency) }}</p>
                <p v-if="daily.usage.unpriced_calls">{{ daily.usage.unpriced_calls }} 次请求费用未知，以服务商账单为准。</p>
                <p v-else-if="!daily.usage.estimates.length">暂无费用估算。</p>
                <p v-for="hit in reminderHits" :key="hit.currency" role="status">{{ hit.currency }} 可估费用已达到提醒金额。</p>
              </section>
            </template>
            <section class="editor">
              <h3>费用提醒与停发</h3>
              <p v-if="!daily.budget">费用设置未读取，暂不可操作。</p>
              <fieldset :disabled="!daily.canWrite || !daily.budget?.etag">
                <label>币种 <select v-model="daily.money.currency"><option>CNY</option><option>USD</option><option v-for="limit in daily.budget?.data.limits.filter(item => !['CNY','USD'].includes(item.currency))" :key="limit.currency">{{ limit.currency }}</option></select></label>
                <label>提醒金额（留空关闭） <input v-model="reminder" type="number" min="0.000001" step="0.000001"></label>
                <div class="actions"><button class="btn" type="button" @click="daily.saveBudget()">保存费用设置</button>
                  <button class="btn" type="button" @click="daily.saveBudget(!daily.budget?.data.paused)">{{ daily.budget?.data.paused ? '恢复生成' : '暂停新生成' }}</button></div>
              </fieldset>
            </section>
            <section class="editor">
              <h3>学习外发授权</h3>
              <p v-if="!daily.permissionsKnown">授权状态未读取。</p>
              <p v-else-if="!daily.permissionRows.length && !daily.permissionsIncomplete">暂无学习外发授权。</p>
              <p v-if="daily.permissionsIncomplete">部分授权用途暂未读取到。</p>
              <button v-if="owner && (!daily.permissionsKnown || daily.permissionsIncomplete || daily.permissionRows.some(row => row.status === 'unknown'))"
                class="link" type="button" :disabled="daily.busy" @click="daily.readPermissions">
                重新读取授权状态
              </button>
              <div v-for="row in daily.permissionRows" :key="row.purpose" class="entry">
                <span>{{ purposes[row.purpose] }} · {{ permissionStates[row.status] }}</span>
                <button v-if="row.permissionId" type="button" class="link" :disabled="!daily.canWrite"
                  @click="daily.withdraw(row.purpose)">
                  撤回{{ purposes[row.purpose] }}授权
                </button>
              </div>
              <div class="actions">
                <label>学习用途 <select v-model="daily.choice" :disabled="!daily.canWrite">
                  <option v-for="(label, purpose) in daily.purposes" :key="purpose" :value="purpose">{{ label }}</option>
                </select></label>
                <button type="button" class="btn" :disabled="!daily.canWrite" @click="daily.readScopes()">查看授权范围</button>
                <button type="button" class="btn" :disabled="!daily.canWrite" @click="daily.readScopes(true)">查看全部七项</button>
              </div>
              <div v-for="scope in daily.scopes" :key="scope.purpose" class="entry">
                <div><h3>{{ daily.purposes[scope.purpose] }}</h3><p>{{ scope.base_url }} · {{ scope.model_id }}</p><p>{{ scope.data_categories?.join('、') }}</p>
                  <p>{{ scope.state === 'available' ? '可能计费，以服务商账单为准。' : '当前用途暂不可授权。' }}</p></div>
              </div>
              <button v-if="daily.scopes.length" class="btn save" type="button" :disabled="!daily.canWrite || daily.scopes.some(item => !item.scope_id || item.state !== 'available')" @click="daily.authorize">确认学习外发授权</button>
            </section>
          </template>
          <template v-else>
            <template v-if="section === 'general'">
              <div class="entry"><h3>首页默认视图</h3><div class="select">
                <select v-model="daily.preferences.home_view" aria-label="首页默认视图" :disabled="!daily.canWrite || !daily.general?.etag">
                  <option :value="null">沿用当前规则</option><option value="recent">最近学习</option><option value="shared">共享课程</option>
                </select><Icon name="down" /></div></div>
              <div class="entry"><h3>界面语言</h3><div class="select">
                <select v-model="daily.preferences.locale" aria-label="界面语言" :disabled="!daily.canWrite || !daily.general?.etag">
                  <option :value="null">沿用应用默认</option><option value="zh-CN">简体中文</option>
                </select><Icon name="down" /></div></div>
            </template>
            <div class="entry">
              <div><h3>默认语言模型</h3><p>{{ daily.routing ? daily.models.find(item => item.id === daily.routing?.data.default_model_id)?.display_name || '尚未选择' : '暂未读取到默认模型' }}</p></div>
              <button type="button" class="link" @click="choose('models')">查看语言模型<Icon name="next" /></button>
            </div>
            <template v-if="section === 'tasks'">
              <ul class="settings-tasks">
                <li v-for="(task, purpose) in daily.purposes" :key="purpose" class="entry">
                  <div><h3>{{ task }}</h3><p v-if="routeStates[daily.routing?.data.effective?.[purpose as Purpose]?.state ?? '']">{{ routeStates[daily.routing?.data.effective?.[purpose as Purpose]?.state ?? ''] }}</p></div>
                  <div class="select"><select v-model="daily.routeDraft.overrides[purpose as Purpose]" :aria-label="task" :disabled="!daily.canWrite || !daily.routing?.etag">
                    <option :value="null">跟随默认模型</option><option v-for="item in daily.models" :key="item.id" :value="item.id">{{ item.display_name }}</option>
                  </select><Icon name="down" /></div>
                </li>
              </ul>
              <div class="callout">改选模型后，按实际提供方和用途确认学习外发授权。</div>
            </template>
            <div class="actions">
              <button v-if="section === 'tasks'" type="button" class="link push" :disabled="!daily.canWrite || !daily.routing?.etag" @click="daily.routeDraft.overrides = inherited()">全部跟随默认</button>
              <button type="button" class="btn save" :disabled="!daily.canWrite || !(section === 'tasks' ? daily.routing?.etag : daily.general?.etag)"
                @click="section === 'tasks' ? daily.saveRouting() : daily.saveGeneral()">保存设置</button>
            </div>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped src="./basic-settings.css"></style>
