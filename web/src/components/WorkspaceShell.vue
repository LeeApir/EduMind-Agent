<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
const props = defineProps<{ page: string; focusKey?: string; dynamic?: boolean; compactLesson?: boolean; courseActive?: boolean; testCourseCatalog?: boolean }>();
const emit = defineEmits<{ navigate: [page: string] }>();
const sidebarPreferenceKey = 'edumind:workspace:sidebar';
function readSidebarPreference(): boolean | undefined {
  try {
    const value = localStorage.getItem(sidebarPreferenceKey);
    if (value === 'collapsed' || value === 'expanded') return value === 'collapsed';
  } catch { /* Use the page default when storage is unavailable. */ }
}
const sidebarPreference = ref(readSidebarPreference());
const collapsed = computed(() => sidebarPreference.value ?? Boolean(props.courseActive));
const sidebarToggleLabel = computed(() => collapsed.value ? '展开侧栏' : '收起侧栏');
function toggleSidebar(): void {
  const next = !collapsed.value;
  sidebarPreference.value = next;
  try {
    localStorage.setItem(sidebarPreferenceKey, next ? 'collapsed' : 'expanded');
  } catch { /* The current workspace still remembers the choice. */ }
}
const open = ref(false);
const menuButton = ref<HTMLButtonElement>();
const navigation = ref<HTMLElement>();
const content = ref<HTMLElement>();
let mobile: MediaQueryList | undefined;
function resize(): void { if (!mobile?.matches) open.value = false; }
onMounted(() => { mobile = window.matchMedia?.('(max-width: 850px)'); mobile?.addEventListener('change', resize); });
onBeforeUnmount(() => mobile?.removeEventListener('change', resize));
function close(): void { open.value = false; void nextTick(() => menuButton.value?.focus()); }
function trap(event: KeyboardEvent): void {
  if (!open.value) return;
  if (event.key === 'Escape') { event.preventDefault(); close(); }
  if (event.key !== 'Tab') return;
  const targets = [menuButton.value, ...Array.from(navigation.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled):not(.workspace-sidebar-toggle)') ?? [])].filter((el): el is HTMLButtonElement => !!el);
  if (!targets.length) return;
  if (event.shiftKey && document.activeElement === targets[0]) { event.preventDefault(); targets[targets.length - 1]?.focus(); }
  else if (!event.shiftKey && document.activeElement === targets[targets.length - 1]) { event.preventDefault(); targets[0]?.focus(); }
}
async function toggle(): Promise<void> { open.value = !open.value; if (open.value) { await nextTick(); navigation.value?.querySelector<HTMLButtonElement>('nav button')?.focus(); } }
watch(() => props.focusKey ?? props.page, async () => { open.value = false; await nextTick(); const heading = Array.from(content.value?.querySelectorAll<HTMLElement>('h1') ?? []).find(h => !h.closest('[style*="display: none"]')); if (heading) { heading.tabIndex = -1; heading.focus(); } else content.value?.focus(); });
const links = computed(() => [
  { id: 'learning', label: '学习首页', icon: 'M3 5h8a3 3 0 0 1 3 3v12a3 3 0 0 0-3-3H3zm18 0h-4a3 3 0 0 0-3 3v12a3 3 0 0 1 3-3h4z' },
  { id: 'graph', label: '图谱与路径', icon: 'M9 7h6m-8 2v6m10-6v6m-8 2h6M5 5h4v4H5zm10 0h4v4h-4zM5 15h4v4H5zm10 0h4v4h-4z' },
  { id: 'profile', label: '画像与掌握度', icon: 'M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0zm-4 0a6 6 0 1 0-12 0 6 6 0 0 0 12 0z' },
  { id: 'history', label: '学习记录', icon: 'M21 12a9 9 0 1 0-18 0 9 9 0 0 0 18 0zm-9-6v6l3 2' },
  { id: 'catalog', label: props.testCourseCatalog ? '测试课程目录' : '签核课程目录', icon: 'M5 3h14v18H5zm3 5h8m-8 4h8m-8 4h5' },
  { id: 'legacy', label: '原学习入口', icon: 'M14 3h7v7m0-7-9 9m8 1v7H4V4h7' },
]);
function navigate(destination: string): void {
  if (open.value && destination === (props.focusKey ?? props.page)) close();
  emit('navigate', destination);
}
</script>
<template>
  <div
    class="workspace-shell"
    :class="{ 'workspace-shell--collapsed': collapsed }"
    @keydown="trap"
  >
    <a
      class="skip-link"
      href="#workspace-main"
      :inert="open ? true : undefined"
    >跳到主要内容</a>
    <button
      ref="menuButton"
      class="mobile-menu secondary"
      type="button"
      aria-controls="workspace-navigation"
      :aria-expanded="open"
      @click="toggle"
    >
      {{ open ? '关闭导航' : '打开导航' }}
    </button>
    <aside
      id="workspace-navigation"
      ref="navigation"
      class="workspace-sidebar"
      :class="{ 'is-open': open }"
    >
      <div class="workspace-sidebar-header">
        <button
          class="workspace-brand"
          type="button"
          aria-label="EduMind 学习首页"
          @click="navigate('learning')"
        >
          <span
            class="workspace-brand-mark"
            aria-hidden="true"
          >启</span>
          <span class="workspace-brand-label">启智学伴<small>EduMind</small></span>
        </button>
        <button
          class="workspace-sidebar-toggle"
          type="button"
          :title="sidebarToggleLabel"
          :aria-label="sidebarToggleLabel"
          :aria-expanded="!collapsed"
          aria-controls="workspace-navigation-links"
          @click="toggleSidebar"
        >
          <span
            v-if="collapsed"
            class="workspace-brand-mark workspace-toggle-mark"
            aria-hidden="true"
          >启</span>
          <svg
            class="workspace-toggle-icon"
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm5 0v16" /><path :d="collapsed ? 'm13 9 3 3-3 3' : 'm16 9-3 3 3 3'" /></svg>
        </button>
      </div>
      <div
        id="workspace-navigation-links"
        class="workspace-sidebar-links"
      >
        <nav aria-label="主导航">
          <p class="workspace-caption">
            我的学习空间
          </p>
          <template
            v-for="link in links"
            :key="link.id"
          >
            <button
              v-if="link.id !== 'legacy' || dynamic"
              type="button"
              :aria-label="link.label"
              :aria-current="page === link.id ? 'page' : undefined"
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
          <p class="workspace-caption">
            设置
          </p>
          <button
            type="button"
            aria-label="模型设置"
            :aria-current="['connections','preferences'].includes(page) ? 'page' : undefined"
            @click="navigate('connections')"
          >
            <svg
              viewBox="0 0 24 24"
              aria-hidden="true"
            ><path d="M4 7h16M4 17h16M8 4v6m8 4v6" /></svg>
            <span
              class="workspace-nav-label"
              aria-hidden="true"
            >模型设置</span>
          </button>
        </nav>
      </div>
    </aside>
    <div
      class="workspace-body"
      :inert="open ? true : undefined"
    >
      <header
        v-if="!compactLesson"
        class="workspace-topline"
      >
        学习空间 / {{ ['connections','preferences'].includes(page) ? '模型设置' : links.find(link => link.id === page)?.label }}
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
