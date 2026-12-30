<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import type { AccountCredentials } from '../api/auth';
import EduMindMark from './EduMindMark.vue';

const props = defineProps<{ reason: string; account?: string | null; expiresAt?: string; remember?: boolean; busy: boolean; error: string }>();
const emit = defineEmits<{ close: []; submit: [action: 'login' | 'register', credentials: AccountCredentials] }>();
const dialog = ref<HTMLDialogElement>();
const registering = ref(false);
const values = reactive({ identifier: '', password: '', confirmation: '' });
const rememberChoice = ref(false);
const revealed = reactive({ password: false, confirmation: false });
const errors = reactive({ identifier: '', password: '', confirmation: '' });
const serverError = ref(props.error);
watch(() => props.error, value => { serverError.value = value; });

const labels = { identifier: '用户名或邮箱', password: '密码', confirmation: '确认密码' };
type Field = keyof typeof labels;
const fields = computed<Field[]>(() => registering.value
  ? ['identifier', 'password', 'confirmation'] : ['identifier', 'password']);
const icons = {
  person:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-1a6 6 0 0 1 6-5.5h4a6 6 0 0 1 6 5.5v1',
  lock:'M7 10V7a5 5 0 0 1 10 0v3M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2Zm6 4v3',
  eye:'M2 12Q12-4 22 12Q12 28 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  hiddenEye:'M3 3l18 18M9 5q7-2 13 7l-3 4M6 7q-2 2-4 5 6 10 14 6M9 10q-2 6 5 5',
};

onMounted(() => {
  dialog.value?.showModal?.();
  if (!props.account) {
    if (window.matchMedia?.('(pointer:fine)').matches) focusField('identifier');
    else dialog.value?.focus();
  }
});
onBeforeUnmount(() => {
  clearSecrets();
  dialog.value?.close?.();
});
function clearSecrets() {
  values.password = values.confirmation = '';
  revealed.password = revealed.confirmation = false;
}
function close() {
  if (props.busy) return;
  clearSecrets();
  emit('close');
}
function backdrop(event: MouseEvent) {
  const rect = dialog.value!.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right
    || event.clientY < rect.top || event.clientY > rect.bottom) close();
}
function focusField(key: Field) {
  void nextTick(() => dialog.value?.querySelector<HTMLInputElement>('#account-' + key)?.focus());
}
function select(register: boolean) {
  if (props.busy || registering.value === register) return;
  registering.value = register;
  clearSecrets();
  errors.identifier = errors.password = errors.confirmation = serverError.value = '';
  if (dialog.value) dialog.value.scrollTop = 0;
}
function toggle(key: keyof typeof revealed) {
  revealed[key] = !revealed[key];
  focusField(key);
}
function submit() {
  if (props.busy) return;
  const length = [...values.password].length;
  serverError.value = '';
  errors.identifier = values.identifier.trim() ? '' : '请输入用户名或邮箱';
  errors.password = !length ? '请输入密码' : length < 15 || length > 128 ? '密码需要 15–128 个字符' : '';
  errors.confirmation = !registering.value ? '' : !values.confirmation ? '请再次输入密码'
    : values.password !== values.confirmation ? '两次输入的密码不一致' : '';
  const first = fields.value.find(key => errors[key]);
  if (first) return focusField(first);
  emit('submit', registering.value ? 'register' : 'login', {
    identifier: values.identifier, password: values.password, remember_me: rememberChoice.value,
  });
}
</script>

<template>
  <dialog
    ref="dialog"
    class="account-dialog"
    :class="{ registering }"
    :aria-label="account ? '个人账号' : 'EduMind 登录与注册'"
    :aria-describedby="account ? undefined : 'account-reason'"
    @cancel.prevent="close"
    @click.self="backdrop"
  >
    <button
      class="close"
      aria-label="关闭账号窗口"
      :disabled="busy"
      @click="close"
    >
      <svg
        viewBox="0 0 24 24"
        aria-hidden="true"
      ><path d="M6 6l12 12M18 6 6 18" /></svg>
    </button>
    <template v-if="account">
      <h2>个人账号</h2>
      <dl>
        <dt>用户名或邮箱</dt><dd>{{ account }}</dd>
        <dt>保持登录</dt><dd>{{ remember ? '已开启' : '未开启' }}</dd>
        <dt v-if="expiresAt">
          会话有效期至
        </dt>
        <dd v-if="expiresAt">
          {{ new Date(expiresAt).toLocaleString() }}
        </dd>
      </dl>
    </template>
    <template v-else>
      <span
        id="account-reason"
        hidden
      >{{ reason }}</span>
      <div class="mast">
        <svg
          class="leaves"
          preserveAspectRatio="none"
          viewBox="0 0 440 90"
          aria-hidden="true"
          fill="none"
          stroke="currentColor"
        >
          <path d="M-10 26Q88 23 167 82Q64 43 -10 49M-10 36Q78 36 167 82Q58 51 -10 62M450 26Q352 23 273 82Q376 43 450 49M450 36Q362 36 273 82Q382 51 450 62" />
        </svg>
        <div id="wordmark">
          <EduMindMark class="mark" /><b>Edu<span>Mind</span></b>
        </div>
      </div>
      <div
        class="tabs"
        role="group"
        aria-label="账号操作"
      >
        <button
          :aria-pressed="!registering"
          :disabled="busy"
          @click="select(false)"
        >
          登录
        </button>
        <button
          :aria-pressed="registering"
          :disabled="busy"
          @click="select(true)"
        >
          注册
        </button>
      </div>
      <form
        novalidate
        @submit.prevent="submit"
      >
        <div
          v-for="key in fields"
          :key="key"
          class="field"
        >
          <label :for="'account-' + key">{{ labels[key] }}</label>
          <div class="box">
            <svg
              viewBox="0 0 24 24"
              aria-hidden="true"
            ><path :d="key === 'identifier' ? icons.person : icons.lock" /></svg>
            <input
              :id="'account-' + key"
              v-model="values[key]"
              required
              :disabled="busy"
              :type="key === 'identifier' || revealed[key] ? 'text' : 'password'"
              :maxlength="key === 'identifier' ? 254 : undefined"
              :placeholder="key === 'identifier' ? '请输入用户名或邮箱' : key === 'confirmation' ? '请再次输入密码' : registering ? '15–128 个字符' : '请输入密码'"
              :autocomplete="key === 'identifier' ? 'username' : registering ? 'new-password' : 'current-password'"
              autocapitalize="off"
              spellcheck="false"
              :aria-invalid="!!errors[key]"
              :aria-describedby="errors[key] ? key + '-error' : undefined"
              @input="errors[key] = ''"
            >
            <button
              v-if="key !== 'identifier'"
              type="button"
              class="reveal"
              :disabled="busy"
              :aria-controls="'account-' + key"
              :aria-label="(revealed[key] ? '隐藏' : '显示') + labels[key]"
              @click="toggle(key)"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><path :d="revealed[key] ? icons.hiddenEye : icons.eye" /></svg>
            </button>
          </div>
          <small
            v-if="errors[key]"
            :id="key + '-error'"
          >{{ errors[key] }}</small>
        </div>
        <div class="options">
          <label><input
            v-model="rememberChoice"
            type="checkbox"
            :disabled="busy"
          >保持登录</label>
        </div>
        <p
          v-if="registering"
          id="keep"
        >
          注册后保留当前访客的学习进度和作答记录。
        </p>
        <p
          v-if="serverError"
          role="alert"
        >
          {{ serverError }}
        </p>
        <button
          id="submit"
          type="submit"
          :disabled="busy"
        >
          {{ busy ? '正在提交…' : registering ? '创建账号' : '登录' }}
        </button>
      </form>
    </template>
  </dialog>
</template>

<style scoped>
.account-dialog { --ink:#192641;--line:#e3e8f1;--motion:240ms ease; margin:auto;background:white;font:15px/1.55 "PingFang SC","Microsoft YaHei",system-ui,sans-serif; }
button,input { font:inherit;color:inherit;border:0;background:none;padding:0; }
button { display:inline-flex;justify-content:center;align-items:center;cursor:pointer; }
button:disabled { opacity:.6;cursor:wait; }
button:focus-visible { outline:3px solid #7093f4;outline-offset:2px; }
.box input { outline:none;box-shadow:none;border-radius:0; }
.box input::placeholder { color:#8994a8; }
.box svg,.close svg { width:19px;height:19px;flex:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;fill:none; }
.box > svg:first-child { width:18px;height:18px; }
.close { width:34px;height:34px; }
#submit { background:var(--blue);color:white; }
#submit:hover { background:#2547ca; }
[role=alert] { color:#b33325;font-size:14px; }
dl { display:grid;grid-template-columns:auto 1fr;gap:15px;margin:24px 0 4px; }
dt { color:#69788e; }
dd { margin:0;text-align:right;overflow-wrap:anywhere; }
.account-dialog{--blue:#3658db;--muted:#61708b;width:min(432px,calc(100vw - 28px));max-width:100%;max-height:calc(100dvh - 24px);padding:0 36px 24px;isolation:isolate;border-radius:24px;border:1px solid #fff;color:var(--ink);box-shadow:0 20px 80px #0f20432b,0 3px 15px #1b31500a}
dialog[open]{animation:enter .2s ease-out}
@keyframes enter{from{opacity:0;transform:translateY(7px) scale(.99)}}
:global(body:has(.account-dialog[open])){overflow:hidden}
dialog::backdrop{background:rgba(22,36,66,.22);backdrop-filter:blur(4px)}
.close{position:absolute;right:12px;top:12px;z-index:1;color:#62708b;border-radius:50%}
.close:hover{background:#e8effc}
.mast{margin:0 -36px;min-height:91px;display:grid;place-items:center;position:relative;background:linear-gradient(180deg,#edf3ff,#fff);padding-top:16px}
.leaves{position:absolute;width:100%;height:100%;color:#dae6ff;mask-image:linear-gradient(90deg,transparent,#000 19% 81%,transparent)}
#wordmark{display:flex;align-items:center;gap:8px;font:700 28px/1 system-ui,sans-serif;letter-spacing:-1.25px;z-index:0}
#wordmark span{color:var(--blue)}
#wordmark .mark{width:37px}
.tabs{display:flex;position:relative;border-bottom:1px solid var(--line);margin:0 0 24px}
.tabs button{flex:1;border-radius:8px;font-size:17px;font-weight:550;color:var(--muted);padding:10px 0 13px}
.tabs button[aria-pressed=true]{color:var(--blue);font-weight:650}
.tabs::after{position:absolute;content:"";height:3px;border-radius:3px;bottom:-1px;width:46px;left:calc(25% - 23px);background:var(--blue);transition:left var(--motion)}
.registering .tabs::after{left:calc(75% - 23px)}
.field+.field{margin-top:17px}
.field label{display:block;font-size:14px;font-weight:550;margin-bottom:7px}
.box{display:flex;align-items:center;border-radius:11px;border:1px solid #d5deed;padding:0 0 0 14px;color:#7584a0;gap:10px;background:white;transition:box-shadow .15s,border-color .15s}
.box:focus-within{border-color:#6788ee;box-shadow:0 0 0 3px #edf2ff;color:var(--blue)}
.box input{width:0;min-width:0;flex:1;border:none;padding:0 8px 0 0;color:var(--ink);height:46px;font-size:15px}
.reveal{width:44px;height:44px;flex:none;color:#70809a}
.field small{display:block;margin-top:5px;color:#b33325}
.box:has([aria-invalid=true]){border-color:#d66d63}
.options{display:flex;align-items:center;justify-content:space-between;margin:16px 0 21px;font-size:14px}
.options label{display:flex;gap:8px;align-items:center;color:#455471;cursor:pointer}
.options input{width:16px;height:16px;accent-color:var(--blue);padding:0;margin:0;cursor:pointer}
.options input:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
#keep{margin:-6px 0 16px;line-height:1.55;font-size:13px;color:var(--muted)}
#submit{width:100%;height:46px;font-size:16px;font-weight:600;border-radius:11px;box-shadow:0 4px 10px #2547ca1c}
@media(max-height:690px),(max-width:500px){
 .account-dialog{padding:0 24px 16px;border-radius:18px}
 .mast{min-height:68px;margin:0 -24px;padding-top:10px}
 #wordmark{font-size:24px}
 #wordmark .mark{width:31px}
 .tabs{margin-bottom:16px}
 .tabs button{padding:8px 0}
 .field+.field{margin-top:12px}
 .options{margin:12px 0 16px}
 .box input{font-size:16px;height:43px}
}
@media(prefers-reduced-motion:reduce){*,*::after{animation:none!important;transition:none!important}}
</style>
