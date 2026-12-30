<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import EduMindMark from './EduMindMark.vue';
const props = defineProps<{ page: string; standalone?: boolean; focusKey?: string; preserveFocus?: boolean; dynamic?: boolean; compactLesson?: boolean; courseActive?: boolean; account?: string | null; accountOwner?: string; accountBusy?: boolean; testCourseCatalog?: boolean }>();
const emit = defineEmits<{ navigate: [page: string]; account: []; logout: [] }>();
const sidebarPreferenceKey = 'edumind:workspace:sidebar';
function readSidebarPreference(): boolean | undefined {
  try {
    const value = localStorage.getItem(sidebarPreferenceKey);
    if (value === 'collapsed' || value === 'expanded') return value === 'collapsed';
  } catch { /* Use the page default when storage is unavailable. */ }
}
const sidebarPreference = ref(readSidebarPreference());
const mobile = ref(false);
const drawerOpen = ref(false);
const collapsed = computed(() => mobile.value ? !drawerOpen.value
  : sidebarPreference.value ?? (props.page === 'learning' || Boolean(props.courseActive)));
const brand = ref<HTMLButtonElement>();
const collapseButton = ref<HTMLButtonElement>();
const navigation = ref<HTMLElement>();
const content = ref<HTMLElement>();
const accountMenu = ref<HTMLDetailsElement>();
const accountSummary = ref<HTMLElement>();
let narrowScreen: MediaQueryList | undefined;

function syncViewport(): void {
  const nextMobile = Boolean(narrowScreen?.matches);
  if (nextMobile !== mobile.value && navigation.value?.contains(document.activeElement)) {
    void nextTick(() => brand.value?.focus({ preventScroll: true }));
  }
  mobile.value = nextMobile;
  drawerOpen.value = false;
}
function dismissAccountMenu(event: MouseEvent) {
  const menu = accountMenu.value;
  if (menu?.open && !menu.contains(event.target as Node)) menu.open = false;
}
onMounted(() => {
  document.addEventListener('click', dismissAccountMenu);
  narrowScreen = window.matchMedia?.('(max-width: 850px)');
  syncViewport();
  narrowScreen?.addEventListener('change', syncViewport);
});
onBeforeUnmount(() => {
  document.removeEventListener('click', dismissAccountMenu);
  narrowScreen?.removeEventListener('change', syncViewport);
});

async function setExpanded(expanded: boolean): Promise<void> {
  if (mobile.value) {
    drawerOpen.value = expanded;
  } else {
    sidebarPreference.value = !expanded;
    try {
      localStorage.setItem(sidebarPreferenceKey, expanded ? 'expanded' : 'collapsed');
    } catch { /* Keep the choice during this visit. */ }
  }
  if (!expanded && accountMenu.value) accountMenu.value.open = false;
  await nextTick();
  (expanded ? collapseButton.value : brand.value)?.focus({ preventScroll: true });
}

function handleSidebarKey(event: KeyboardEvent): void {
  if (event.key === 'Escape' && accountMenu.value?.open) {
    event.preventDefault();
    accountMenu.value.open = false;
    accountSummary.value?.focus({ preventScroll: true });
    return;
  }
  if (!drawerOpen.value) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    void setExpanded(false);
  }
  if (event.key !== 'Tab') return;
  const targets = navigation.value?.querySelectorAll<HTMLElement>(
    'button:not(:disabled):not(details:not([open]) button), summary',
  );
  if (!targets?.length) return;
  const first = targets[0]!;
  const last = targets[targets.length - 1]!;
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

watch(() => [props.accountOwner, props.account], () => {
  const accountHadFocus = accountMenu.value?.contains(document.activeElement);
  if (accountMenu.value) accountMenu.value.open = false;
  if (drawerOpen.value) void setExpanded(false);
  else if (accountHadFocus) void nextTick(() => brand.value?.focus({ preventScroll: true }));
});

watch(() => props.focusKey ?? props.page, async () => {
  const hadDrawer = drawerOpen.value;
  drawerOpen.value = false;
  if (accountMenu.value) accountMenu.value.open = false;
  await nextTick();
  if (props.preserveFocus && !hadDrawer) return;
  const heading = Array.from(content.value?.querySelectorAll<HTMLElement>('h1') ?? [])
    .find(item => !item.closest('[style*="display: none"]'));
  if (heading) {
    heading.tabIndex = -1;
    heading.focus();
  } else content.value?.focus();
});
const links = [
  { id: 'learning', label: '学习首页', icon: 'M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z' },
  { id: 'learning-analysis', label: '学习分析', icon: 'M3 20h18M5 15v-4m7 4V4m7 11V8' },
  { id: 'mistakes', label: '错题本', icon: 'M5 3h13q2 0 2 2v14q0 2-2 2H5V3Zm-2 5h4m-4 8h4m4-7 5 5m-5 0 5-5' },
];
const activePage = computed(() => ['history', 'catalog', 'tests'].includes(props.page) ? 'learning' : props.page);
const pageTitles: Record<string, string> = {
  connections: '模型设置', preferences: '模型设置', catalog: '共享课程',
  history: '原有记录', tests: '测试课程目录', graph: '图谱与路径',
};
const pageTitle = computed(() => pageTitles[props.page] ?? links.find(link => link.id === props.page)?.label);

async function navigate(destination: string): Promise<void> {
  if (accountMenu.value?.open) {
    accountMenu.value.open = false;
    accountSummary.value?.focus({ preventScroll: true });
  }
  if (drawerOpen.value) await setExpanded(false);
  emit('navigate', destination);
}

async function accountAction(action: 'account' | 'logout'): Promise<void> {
  if (accountMenu.value?.open) {
    accountMenu.value.open = false;
    accountSummary.value?.focus({ preventScroll: true });
  }
  if (drawerOpen.value && action === 'logout') await setExpanded(false);
  if (action === 'account') emit('account');
  else emit('logout');
}
</script>
<template>
  <div
    class="workspace-shell"
    :class="{ 'workspace-shell--collapsed': collapsed, 'workspace-standalone': standalone, 'workspace-home': page === 'learning' && !courseActive }"
  >
    <a
      class="skip-link"
      href="#workspace-main"
      :inert="drawerOpen ? true : undefined"
    >跳到主要内容</a>
    <aside
      v-show="!standalone"
      ref="navigation"
      class="workspace-sidebar"
      :class="{ 'is-open': drawerOpen }"
      @keydown="handleSidebarKey"
    >
      <div
        class="workspace-sidebar-backdrop"
        aria-hidden="true"
        @click="setExpanded(false)"
      />
      <div class="workspace-sidebar-header">
        <button
          ref="brand"
          class="workspace-brand"
          type="button"
          :aria-label="collapsed ? '展开侧栏' : 'EduMind 学习首页'"
          :title="collapsed ? '展开侧栏' : 'EduMind 学习首页'"
          :aria-expanded="collapsed ? false : undefined"
          :aria-controls="collapsed ? 'workspace-navigation' : undefined"
          @click="collapsed ? setExpanded(true) : navigate('learning')"
        >
          <span
            class="workspace-brand-art"
            aria-hidden="true"
          >
            <EduMindMark class="workspace-brand-mark" />
            <svg
              class="workspace-expand-icon"
              viewBox="0 0 24 24"
            >
              <path d="M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm5 0v16m4-11 3 3-3 3" />
            </svg>
          </span>
          <span class="workspace-brand-label">Edu<b>Mind</b></span>
        </button>
        <button
          v-if="!collapsed"
          ref="collapseButton"
          class="workspace-sidebar-toggle"
          type="button"
          title="收起侧栏"
          aria-label="收起侧栏"
          aria-expanded="true"
          aria-controls="workspace-navigation"
          @click="setExpanded(false)"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <path d="M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm5 0v16m7-11-3 3 3 3" />
          </svg>
        </button>
      </div>
      <div
        id="workspace-navigation"
        class="workspace-sidebar-panel"
        :inert="mobile && !drawerOpen ? true : undefined"
      >
        <div class="workspace-sidebar-links">
          <nav aria-label="主导航">
            <template
              v-for="link in links"
              :key="link.id"
            >
              <button
                type="button"
                :aria-label="link.label"
                :aria-current="activePage === link.id ? 'page' : undefined"
                @click="navigate(link.id)"
              >
                <svg
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path :d="link.icon" /></svg>
                <span
                  class="workspace-nav-label"
                  aria-hidden="true"
                >{{ link.label }}</span>
              </button>
            </template>
          </nav>
          <nav
            class="workspace-settings"
            aria-label="设置"
          >
            <button
              type="button"
              title="设置"
              aria-label="模型设置"
              :aria-current="['connections','preferences'].includes(page) ? 'page' : undefined"
              @click="navigate('connections')"
            >
              <svg
                viewBox="0 0 24 24"
                aria-hidden="true"
              ><path d="m10 2-.6 2.4-2 .9-2.2-1.1L2.5 9l1.9 1.5v3L2.5 15l2.7 4.8 2.2-1.1 2 .9L10 22h4l.6-2.4 2-.9 2.2 1.1 2.7-4.8-1.9-1.5v-3L21.5 9l-2.7-4.8-2.2 1.1-2-.9L14 2ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0" /></svg>
              <span
                class="workspace-nav-label"
                aria-hidden="true"
              >设置</span>
            </button>
          </nav>
        </div>
        <div class="workspace-account">
          <details
            v-if="account"
            :key="accountOwner ?? account"
            ref="accountMenu"
          >
            <summary
              ref="accountSummary"
              :title="account"
              :aria-label="'账号菜单：' + account"
            >
              <span
                class="account-avatar"
                aria-hidden="true"
              >{{ [...account][0]?.toUpperCase() }}</span>
              <span class="account-label">{{ account }}</span>
            </summary>
            <div class="workspace-account-actions">
              <strong>{{ account }}</strong>
              <button
                type="button"
                @click="accountAction('account')"
              >
                <svg
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path d="M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-1a6 6 0 0 1 6-5.5h4a6 6 0 0 1 6 5.5v1" /></svg>
                个人账号
              </button>
              <button
                v-if="testCourseCatalog"
                type="button"
                :aria-current="page === 'tests' ? 'page' : undefined"
                @click="navigate('tests')"
              >
                测试课程目录
              </button>
              <button
                type="button"
                :disabled="accountBusy"
                @click="accountAction('logout')"
              >
                <svg
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                ><path d="M10 4H5v16h5M9 12h12m-5-5 5 5-5 5" /></svg>
                退出登录
              </button>
            </div>
          </details>
          <button
            v-else
            type="button"
            aria-label="登录 / 注册"
            title="登录 / 注册"
            :disabled="accountBusy"
            @click="accountAction('account')"
          >
            <span
              class="account-avatar"
              aria-hidden="true"
            >访</span>
            <span class="account-label">登录 / 注册</span>
          </button>
        </div>
      </div>
    </aside>
    <div
      class="workspace-body"
      :inert="drawerOpen && !standalone ? true : undefined"
    >
      <header
        v-if="!standalone && !compactLesson && (page !== 'learning' || courseActive)"
        class="workspace-topline"
      >
        学习空间<span v-if="pageTitle"> / {{ pageTitle }}</span>
      </header>
      <div
        id="workspace-main"
        ref="content"
        tabindex="-1"
        class="workspace-content"
      >
        <slot />
      </div>
    </div>
  </div>
</template>

<style scoped>
.workspace-shell.workspace-standalone { display:block; background:white; }
.workspace-standalone > .workspace-body { margin:0; padding:0; }
.workspace-standalone .workspace-content { padding:0; }

.workspace-account { padding-top:10px; }
.workspace-account summary,.workspace-account button { display:flex; width:100%; align-items:center; gap:9px; min-height:42px; padding:7px; color:var(--ink); background:transparent; border:0; border-radius:8px; text-align:left; cursor:pointer; }
.workspace-account summary:hover,.workspace-account button:hover,.workspace-account button[aria-current] { background:var(--accent-soft); }
.workspace-account summary::marker { content:''; }
.workspace-account details { position:relative; }
.account-avatar { display:grid; flex:none; place-items:center; width:34px; height:34px; border-radius:50%; color:#384ba0; font:600 17px/1 system-ui; background:linear-gradient(125deg,#d0dcff,#eae6ff); }
.account-label { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.workspace-account-actions { position:absolute; z-index:2; bottom:calc(100% + 6px); left:0; padding:6px; width:192px; border:1px solid var(--line); border-radius:15px; background:white; box-shadow:0 12px 42px #19295524; }
.workspace-account-actions strong { display:block; padding:9px 13px 12px; border-bottom:1px solid var(--line); overflow-wrap:anywhere; }
.workspace-account-actions button { padding:9px 13px; gap:10px; font-size:14px; }
.workspace-account-actions svg { width:20px; height:20px; stroke:currentColor; fill:none; stroke-linecap:round; stroke-linejoin:round; stroke-width:1.7; }
@media (min-width:851px) {
  .workspace-shell--collapsed .account-label { display:none; }
  .workspace-account-actions {
    left:calc(100% + 24px);
    bottom:0;
    width:204px;
    max-height:calc(100dvh - 24px);
    overflow-y:auto;
  }
}
</style>
