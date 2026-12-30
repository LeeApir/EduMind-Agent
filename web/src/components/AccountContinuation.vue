<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue';
import { readSession } from '../api/auth';
import { settingsRequest, purposes, type DispatchScope } from '../api/accountSettings';

const props = defineProps<{
  owner: string; purpose: 'classroom' | 'handout'; disabled: boolean; costRisk?: boolean;
  submit: (permission: string) => Promise<void>;
}>();
const dialog = ref<HTMLDialogElement>();
const scope = ref<DispatchScope>();
const busy = ref(false);
const costAccepted = ref(false);
const error = ref('');
const controller = new AbortController();
onBeforeUnmount(() => controller.abort());

async function confirmScope() {
  if (busy.value || props.disabled) return;
  busy.value = true;
  error.value = '';
  scope.value = undefined;
  costAccepted.value = false;
  const { signal } = controller;
  try {
    const session = await readSession(signal);
    if (session.guest || session.owner !== props.owner) throw new Error();
    const { data } = await settingsRequest<{ scopes: DispatchScope[] }>(
      '/dispatch-scopes?purposes=' + props.purpose, { signal });
    const matches = data.scopes.filter(item => item.purpose === props.purpose);
    const item = matches[0];
    if (matches.length !== 1 || !item || item.state !== 'available' || !item.scope_id ||
        !item.base_url || !item.model_id || !item.data_categories?.length || props.disabled) throw new Error();
    scope.value = item;
    dialog.value?.showModal();
  } catch {
    if (!signal.aborted) error.value = '无法确认当前模型的授权范围，请检查设置后再试。';
  } finally {
    busy.value = false;
  }
}

async function authorize() {
  if (props.costRisk && !costAccepted.value) return;
  if (busy.value || props.disabled || !scope.value || !dialog.value?.open) return;
  busy.value = true;
  const { signal } = controller;
  try {
    const session = await readSession(signal);
    if (signal.aborted || props.disabled || !scope.value || !dialog.value?.open) return;
    if (session.guest || session.owner !== props.owner) throw new Error();
    const result = await settingsRequest<{ id: string; state: string }>('/dispatch-permissions', {
      method: 'POST', csrf: session.csrf, signal, body: { accepted: true, scope_ids: [scope.value.scope_id] },
    });
    if (signal.aborted || !dialog.value?.open || props.disabled) return;
    if (typeof result.data.id !== 'string' || !result.data.id || result.data.state !== 'active') throw new Error();
    dialog.value.close();
    await props.submit(result.data.id);
  } catch {
    if (!signal.aborted) error.value = '未能确认授权，请在设置中核对授权状态。';
    dialog.value?.close();
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <button type="button" class="secondary" :disabled="disabled || busy" @click="confirmScope">
    {{ purpose === 'classroom' ? '用当前模型继续课堂' : '用当前模型重试讲义' }}
  </button>
  <p v-if="error" role="alert">{{ error }}</p>
  <dialog ref="dialog" aria-label="确认学习外发授权" @cancel.prevent="!busy && dialog?.close()">
    <h2>确认{{ purposes[purpose] }}授权</h2>
    <template v-if="scope">
      <p>接收方 {{ scope.base_url }}</p>
      <p>模型 {{ scope.model_id }}</p>
      <p>发送内容 {{ scope.data_categories.join('、') }}</p>
      <p>将授权此用途使用当前模型，继续生成可能计费。</p>
    </template>
    <button type="button" class="secondary" autofocus :disabled="busy" @click="dialog?.close()">取消</button>
    <template v-if="costRisk && !costAccepted">
      <p>上次请求可能已计费，继续可能再次计费。</p>
      <button type="button" class="primary" :disabled="busy || disabled" @click="costAccepted = true">我接受重复计费风险</button>
    </template>
    <button v-else type="button" class="primary" :disabled="busy || disabled" @click="authorize">确认授权并继续</button>
  </dialog>
</template>

<style scoped>
dialog { width:min(460px, calc(100vw - 32px)); border:0; border-radius:16px; padding:22px; color:var(--ink); overflow-wrap:anywhere; }
dialog::backdrop { background:#14213d55; }
dialog button { margin:4px; }
</style>
