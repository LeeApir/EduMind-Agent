<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  courseKey, saveCourse, saveFolder, removeFolder, type LibraryEdit, listFolders, listLibrary, type Folder, type LibraryCourse, type LibraryQuery,
  type PersonalCourse, type Scope, type SharedCourse, type State,
} from '../api/courseLibrary';
import CourseLibraryCover from './CourseLibraryCover.vue';
import CourseLibraryMenu from './CourseLibraryMenu.vue';
import CourseLibraryFolderArt from './CourseLibraryFolderArt.vue';
import CourseLibraryEditDialog from './CourseLibraryEditDialog.vue';
import { FreeCourseError } from '../api/freeCourses';
import { watchSnapshotReconnect } from '../lessons/courseSnapshots';

const props = defineProps<{ active: boolean; signedIn: boolean; owner: string; sharedEntry?: boolean }>();
const emit = defineEmits<{
  login: [];
  personal: [course: PersonalCourse];
  practice: [course: PersonalCourse];
  shared: [course: SharedCourse];
}>();

type ReturnLocation = {
  key: string;
  scroll: number;
  practice: boolean;
  pages: number;
  owner: string;
  query: LibraryQuery;
};

function readReturnLocation(): ReturnLocation | undefined {
  const value = window.history.state?.courseLibraryReturn as ReturnLocation | undefined;
  return value?.owner === props.owner && (props.signedIn || value.query.scope === 'shared') ? value : undefined;
}

const saved = props.active ? readReturnLocation() : undefined;
const scope = ref<Scope>(saved?.query.scope ?? (props.signedIn && !props.sharedEntry ? 'personal' : 'shared'));
const sort = ref<LibraryQuery['sort']>(saved?.query.sort ?? 'recent');
const state = ref<LibraryQuery['state']>(saved?.query.state ?? 'all');
const search = ref(saved?.query.q ?? '');
const searching = ref(Boolean(search.value));
const searchField = ref<HTMLInputElement>();
const searchButton = ref<HTMLButtonElement>();
const orderButton = ref<HTMLButtonElement>();
const ordering = ref(false);
const keyword = ref(search.value);
const folderId = ref(saved?.query.folder);
const folders = ref<Folder[]>([]);
const folder = computed(() => folders.value.find(item => item.id === folderId.value));
const courses = ref<LibraryCourse[]>([]);
const cursor = ref<string | null>(null);
const waiting = ref(false);
const error = ref('');
const folderError = ref(false);
const more = ref<HTMLButtonElement>();
const statusLabels: Record<State, string> = {
  queued: '排队中', running: '生成中', ready: '已完成', failed: '生成失败', unavailable: '暂不可用',
};
const query = computed<LibraryQuery>(() => ({
  scope: scope.value, sort: sort.value, state: state.value, q: keyword.value, folder: folderId.value,
}));
const visibleFolders = computed(() => scope.value === 'personal' && !folderId.value && state.value === 'all'
  ? folders.value.filter(item => normalize(item.name).includes(keyword.value)) : []);
const filtered = computed(() => Boolean(keyword.value || state.value !== 'all'));
const grid = ref<HTMLElement>();
let pages = 0;
let returning = saved;
let restoreFrame: number | undefined;
let controller: AbortController | undefined;
let observer: IntersectionObserver | undefined;
let disconnect: (() => void) | undefined;
let searchTimer: ReturnType<typeof setTimeout> | undefined;

const editing = ref<LibraryEdit>();
const pending = ref(false);
const feedback = ref('');
const dragged = ref<PersonalCourse>();
const dropTarget = ref('');
let mutation: AbortController | undefined;
const createKeys = new Map<string, string>();

function cancel() {
  editing.value = undefined;
  feedback.value = '';
}

function resetOrganizer() {
  mutation?.abort();
  pending.value = false;
  cancel();
  dragged.value = undefined;
  dropTarget.value = '';
  createKeys.clear();
}
watch([scope, () => props.owner, () => props.active, () => props.signedIn], resetOrganizer);
onBeforeUnmount(resetOrganizer);

function begin(edit: LibraryEdit) {
  feedback.value = '';
  editing.value = edit;
}

async function commitChange(action: (context: { owner: string; signal: AbortSignal }) => Promise<void>, message: string) {
  if (pending.value || !props.active || !props.signedIn || scope.value !== 'personal') return;
  mutation = new AbortController();
  const { signal } = mutation;
  pending.value = true;
  feedback.value = '';
  try {
    await action({ owner: props.owner, signal });
    if (signal.aborted) return;
    editing.value = undefined;
    feedback.value = message;
    await load();
  } catch (failure) {
    if (signal.aborted) return;
    feedback.value = '暂时无法确认更改，请重试。';
    if (!(failure instanceof FreeCourseError)) return;
    if ([401, 403].includes(failure.status)) {
      clearResults();
      editing.value = undefined;
      feedback.value = '账号或权限已变化，请刷新页面。';
    } else if (failure.code === 'STALE_REVISION' || failure.status === 404) {
      editing.value = undefined;
      feedback.value = '课程或文件夹已变化，请核对最新列表后重新操作。';
      await load();
    } else if (failure.code === 'NAME_TAKEN') {
      feedback.value = '该文件夹名称已存在，请换一个名称。';
    } else if (failure.code === 'KEY_REUSED') {
      feedback.value = '创建请求已失效，请刷新后核对文件夹。';
    } else if (failure.status === 422 || failure.status === 400) {
      feedback.value = '请检查名称及文件夹设置。';
    }
  } finally {
    if (!signal.aborted) pending.value = false;
  }
}

function move(course: PersonalCourse, destination: string | null) {
  if (!course.actions.includes('move') || course.folder_id === destination) return;
  const folder = folders.value.find(item => item.id === destination);
  if (destination && !folder) return;
  void commitChange(context => saveCourse(context, course, { folder_id: destination }),
    folder ? '已移至「' + folder.name + '」' : '已移出文件夹');
}

function save(value: { name: string; color: string; icon: string | null; folderId: string | null }) {
  const edit = editing.value;
  if (!edit || pending.value) return;
  const { name, color, icon } = value;
  const appearance = { name, color, icon };
  switch (edit.kind) {
    case 'move':
      return move(edit.course, value.folderId);
    case 'rename':
      return commitChange(context => saveCourse(context, edit.course, { display_title: name }), '课程名称已更新');
    case 'delete':
      return commitChange(context => removeFolder(context, edit.folder), '文件夹已删除，课程已保留');
    case 'edit':
      return commitChange(context => saveFolder(context, appearance, edit.folder), '文件夹已更新');
    case 'create': {
      const payload = JSON.stringify(appearance);
      const key = createKeys.get(payload) ?? crypto.randomUUID();
      createKeys.set(payload, key);
      return commitChange(async context => {
        await saveFolder(context, appearance, undefined, key);
        if (!context.signal.aborted) createKeys.delete(payload);
      }, '已创建文件夹');
    }
  }
}

function startDrag(event: DragEvent, item: LibraryCourse) {
  if (!('course_id' in item) || !item.actions.includes('move') || pending.value) return;
  dragged.value = item;
  event.dataTransfer?.setData('text/plain', item.display_title);
}

function drop(target: Folder) {
  if (dragged.value) move(dragged.value, target.id);
  dragged.value = undefined;
  dropTarget.value = '';
}

function normalize(value: string) {
  return value.normalize('NFC').trim().replace(/[A-Z]/g, letter => letter.toLowerCase());
}

function resetFilters() {
  searching.value = false;
  clearTimeout(searchTimer);
  search.value = keyword.value = '';
  state.value = 'all';
}

watch(() => props.sharedEntry, shared => {
  if (!props.active || !shared || returning || scope.value === 'shared') return;
  scope.value = 'shared';
  folderId.value = undefined;
  sort.value = 'recent';
  resetFilters();
});

function showSearch(open: boolean) {
  searching.value = open;
  if (open) {
    void nextTick(() => searchField.value?.focus());
  } else {
    clearTimeout(searchTimer);
    search.value = keyword.value = '';
    searchButton.value?.focus({ preventScroll: true });
  }
}

function closeOrder() {
  ordering.value = false;
  orderButton.value?.focus({ preventScroll: true });
}

function leaveOrder(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) ordering.value = false;
}

function changeScope(next: Scope) {
  closeOrder();
  if (next === 'personal' && !props.signedIn) {
    emit('login');
    return;
  }
  scope.value = next;
  sort.value = 'recent';
  folderId.value = undefined;
  resetFilters();
}

function chooseFolder(item?: Folder) {
  folderId.value = item?.id;
  resetFilters();
  sort.value = 'recent';
}

function searchCourses() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { keyword.value = normalize(search.value); }, 220);
}

function clearResults() {
  if (restoreFrame !== undefined) cancelAnimationFrame(restoreFrame);
  pages = 0;
  controller?.abort();
  courses.value = [];
  folders.value = [];
  cursor.value = null;
  error.value = '';
  folderError.value = false;
  waiting.value = false;
}

async function load(append = false) {
  if (!props.active || !props.owner || (append && (!cursor.value || waiting.value))) return;
  if (!append) clearResults();
  controller = new AbortController();
  const signal = controller.signal;
  const request = query.value;
  waiting.value = true;
  error.value = '';
  const folderRead = !append && request.scope === 'personal'
    ? listFolders(signal).catch(() => {
      if (signal.aborted) return;
      folderError.value = true;
    }) : undefined;
  try {
    const page = await listLibrary(request, append ? cursor.value : null, signal);
    if (signal.aborted) return;
    const existing = new Set(courses.value.map(courseKey));
    for (const item of page.items) {
      if (existing.has(courseKey(item))) throw new FreeCourseError(502, 'DUPLICATE_ITEM');
      existing.add(courseKey(item));
    }
    pages++;
    courses.value = [...courses.value, ...page.items];
    cursor.value = page.next;
    const result = await folderRead;
    if (!signal.aborted && result) folders.value = result;
    if (returning && !signal.aborted) {
      await nextTick();
      if (signal.aborted || !returning) return;
      const entry = returning;
      const card = Array.from(grid.value?.querySelectorAll<HTMLElement>('[data-key]') ?? [])
        .find(el => el.dataset.key === entry.key);
      if (card || !cursor.value || pages >= entry.pages) {
        returning = undefined;
        const history = window.history.state;
        if (history?.courseLibraryReturn?.owner === props.owner) {
          window.history.replaceState({ ...history, courseLibraryReturn: null }, '');
        }
        const button = card?.querySelector<HTMLButtonElement>(entry.practice ? '.organize .toggle' : '.course-card');
        if (button && !button.disabled) {
          button.focus({ preventScroll: true });
          restoreFrame = requestAnimationFrame(() => window.scrollTo(0, entry.scroll));
        }
      } else {
        restoreFrame = requestAnimationFrame(() => { if (!signal.aborted) void load(true); });
      }
    }
  } catch (failure) {
    if (signal.aborted) return;
    if (failure instanceof FreeCourseError) {
      if (append && failure.status === 409 && failure.code === 'CURSOR_STALE') {
        void load();
        return;
      }
      if (request.folder && failure.status === 404) {
        returning = undefined;
        chooseFolder();
        return;
      }
      if ([401, 403, 404].includes(failure.status)) {
        clearResults();
        error.value = '当前无法访问此课程列表，请重新核对账号。';
        return;
      }
    }
    error.value = append ? '更多课程读取失败。' : '课程列表读取失败。';
  } finally {
    if (!signal.aborted) waiting.value = false;
  }
}

watch(() => props.active, active => {
  if (!active || returning) return;
  const entry = readReturnLocation();
  if (!entry) return;
  returning = entry;
  scope.value = entry.query.scope;
  sort.value = entry.query.sort;
  state.value = entry.query.state;
  folderId.value = entry.query.folder;
  search.value = keyword.value = entry.query.q;
  searching.value = Boolean(search.value);
}, { flush: 'sync' });

watch([query, () => props.active, () => props.owner], () => {
  if (props.active && props.owner) void load();
  else clearResults();
}, { immediate: true });
watch(more, target => {
  observer?.disconnect();
  if (target) observer?.observe(target);
});
onMounted(() => {
  if (typeof IntersectionObserver !== 'undefined') {
    observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting) && !error.value) void load(true);
    }, { rootMargin: '100px' });
    if (more.value) observer.observe(more.value);
  }
  disconnect = watchSnapshotReconnect(() => { if (props.active) void load(); });
});
onBeforeUnmount(() => {
  clearTimeout(searchTimer);
  if (restoreFrame !== undefined) cancelAnimationFrame(restoreFrame);
  observer?.disconnect();
  controller?.abort();
  disconnect?.();
});

function updateCard(previous: LibraryCourse, current: PersonalCourse) {
  const index = courses.value.indexOf(previous);
  if (index < 0 || !('course_id' in previous)) return;
  if (previous.revision !== current.revision || (state.value !== 'all' && current.classroom.state !== state.value)) {
    void load();
    return;
  }
  courses.value[index] = current;
}

function relativeTime(value: string | null) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  const today = new Date();
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  const days = (day(today) - day(date)) / 86400000;
  if (days === 0) {
    const minutes = Math.floor((today.getTime() - date.getTime()) / 60000);
    return minutes < 1 ? '刚刚' : minutes < 60 ? minutes + ' 分钟前' : Math.floor(minutes / 60) + ' 小时前';
  }
  if (days === 1) return '昨天';
  if (days > 1 && days < 7) return days + ' 天前';
  return date.toLocaleDateString('zh-CN');
}

function caption(item: LibraryCourse) {
  if (!('course_id' in item)) return '共享课程';
  const { state, saved_scenes: saved, planned_scenes: total } = item.classroom;
  if (state === 'ready') return saved ? saved + ' 幕' : statusLabels[state];
  const progress = saved === null ? '' : total ? `${saved}/${total} 幕` : saved ? `${saved} 幕` : '';
  return [statusLabels[state], progress].filter(Boolean).join(' ');
}

function canOpen(item: LibraryCourse) {
  return 'course_id' in item
    ? item.actions.includes('open_course') || item.actions.includes('view_progress')
    : item.actions.includes('open_shared');
}

function rememberCard(item: LibraryCourse, practice: boolean) {
  returning = { key: courseKey(item), scroll: window.scrollY, practice, pages, owner: props.owner, query: query.value };
  window.history.replaceState({ ...window.history.state, courseLibraryReturn: returning }, '');
}
function openPractice(item: PersonalCourse) {
  rememberCard(item, true);
  emit('practice', item);
}
function open(item: LibraryCourse) {
  rememberCard(item, false);
  if ('course_id' in item) emit('personal', item);
  else emit('shared', item);
}
</script>

<template>
  <section
    class="library"
    aria-label="课程与文件夹"
  >
    <div
      class="tools"
      :class="{ inside: folderId }"
    >
      <template v-if="folderId">
        <button
          type="button"
          aria-label="返回全部课程"
          @click="chooseFolder()"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="M20 12H4m7-7-7 7 7 7" /></svg>
        </button>
        <h2>{{ folder?.name ?? '文件夹' }}</h2>
      </template>
      <div
        class="order"
        @focusout="leaveOrder"
        @keydown.esc.stop="closeOrder"
      >
        <button
          ref="orderButton"
          type="button"
          aria-label="课程范围与排序"
          :aria-expanded="ordering"
          @click="orderButton?.focus(); ordering = !ordering"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <path
              v-if="scope === 'shared'"
              d="M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14"
            />
            <path
              v-else
              d="M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20m0 5v5l4 2"
            />
          </svg>
          {{ folderId ? '排序' : scope === 'personal' ? '最近学习' : '共享课程' }}
          <small v-if="sort === 'name'">按名称</small>
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="m6 9 6 6 6-6" /></svg>
        </button>
        <div
          v-if="ordering"
          class="options"
          @mousedown.prevent
        >
          <template v-if="!folderId">
            <button
              type="button"
              :aria-pressed="scope === 'personal'"
              @click="changeScope('personal')"
            >
              最近学习
            </button>
            <button
              type="button"
              :aria-pressed="scope === 'shared'"
              @click="changeScope('shared')"
            >
              共享课程
            </button>
            <hr>
          </template>
          <button
            type="button"
            :aria-pressed="sort === 'recent'"
            @click="sort = 'recent'; closeOrder()"
          >
            最近优先
          </button>
          <button
            type="button"
            :aria-pressed="sort === 'name'"
            @click="sort = 'name'; closeOrder()"
          >
            按名称
          </button>
        </div>
      </div>
      <button
        ref="searchButton"
        type="button"
        aria-label="搜索"
        title="搜索"
        :aria-expanded="searching"
        @click="showSearch(!searching)"
      >
        <svg
          viewBox="0 0 24 24"
          aria-hidden="true"
        ><circle
          cx="10"
          cy="10"
          r="8"
        /><path d="m16 16 6 6" /></svg>
      </button>
      <label
        v-if="scope === 'personal'"
        class="filter"
        title="筛选状态"
      >
        <svg
          viewBox="0 0 24 24"
          aria-hidden="true"
        ><path d="M3 6h18M3 12h12M3 18h6" /></svg>
        <span v-if="state !== 'all'">{{ statusLabels[state] }}</span>
        <select
          v-model="state"
          aria-label="筛选状态"
        >
          <option value="all">全部状态</option>
          <option value="ready">已完成</option>
          <option value="running">生成中</option>
          <option value="failed">生成失败</option>
          <option value="unavailable">暂不可用</option>
        </select>
      </label>
      <button
        v-if="signedIn && scope === 'personal' && !folderId"
        type="button"
        aria-label="新建文件夹"
        title="新建文件夹"
        :disabled="pending"
        @click="begin({ kind: 'create' })"
      >
        <svg
          viewBox="0 0 24 24"
          aria-hidden="true"
        ><path d="M3 4h6l3 3h9q2 0 2 2v10q0 2-2 2H3q-2 0-2-2V6q0-2 2-2Zm9 7v6m-3-3h6" /></svg>
      </button>
    </div>
    <div
      v-if="searching"
      class="searchbox"
      @keydown.esc.prevent="showSearch(false)"
    >
      <input
        ref="searchField"
        v-model="search"
        type="search"
        aria-label="搜索课程"
        :placeholder="scope === 'shared' || folderId ? '搜索课程' : '搜索课程或文件夹'"
        maxlength="120"
        @input="searchCourses"
      >
      <button
        type="button"
        @click="showSearch(false)"
      >
        取消
      </button>
    </div>
    <CourseLibraryEditDialog
      v-if="editing"
      :edit="editing"
      :folders="folders"
      :pending="pending"
      :error="feedback"
      @close="cancel"
      @save="save"
    />
    <p
      v-else-if="feedback"
      role="status"
      class="feedback"
    >
      {{ feedback }}
    </p>
    <p
      v-if="folderError"
      role="alert"
    >
      文件夹读取失败。<button
        type="button"
        @click="load()"
      >
        重试
      </button>
    </p>
    <div
      ref="grid"
      class="course-cards"
    >
      <article
        v-for="item in visibleFolders"
        :key="'folder-' + item.id"
        :class="{ target: dropTarget === item.id }"
        @dragover.prevent="dragged && (dropTarget = item.id)"
        @dragleave="dropTarget = ''"
        @drop.prevent="drop(item)"
      >
        <button
          type="button"
          class="folder-card"
          @click="chooseFolder(item)"
        >
          <CourseLibraryFolderArt
            :color="item.color"
            :icon="item.icon"
            :count="item.course_count"
          />
          <strong :title="item.name">{{ item.name }}</strong>
          <span>{{ item.course_count }} 门课程</span>
        </button>
        <CourseLibraryMenu
          :label="item.name"
          :disabled="pending"
        >
          <button
            type="button"
            @click="begin({ kind: 'edit', folder: item })"
          >
            编辑文件夹
          </button>
          <button
            type="button"
            @click="begin({ kind: 'delete', folder: item })"
          >
            删除文件夹
          </button>
        </CourseLibraryMenu>
      </article>
      <article
        v-for="item in courses"
        :key="courseKey(item)"
        :data-key="courseKey(item)"
        :draggable="'course_id' in item && item.actions.includes('move') && !pending"
        @dragstart="startDrag($event, item)"
        @dragend="dragged = undefined; dropTarget = ''"
      >
        <button
          class="course-card"
          :data-course-id="'course_id' in item ? item.course_id : undefined"
          type="button"
          :disabled="!canOpen(item)"
          @click="open(item)"
        >
          <CourseLibraryCover
            :item="item"
            :owner="owner"
            @updated="updateCard(item, $event)"
            @invalidated="load()"
          />
          <strong :title="item.display_title">{{ item.display_title }}</strong>
          <span class="meta">
            <span :class="'course_id' in item ? item.classroom.state : undefined">{{ caption(item) }}</span>
            <template v-if="'course_id' in item">
              <span
                v-if="item.quiz.state === 'failed'"
                class="failed"
              > · 测验准备失败</span>
              <time
                v-if="item.recent_at"
                :datetime="item.recent_at"
                :title="new Date(item.recent_at).toLocaleString('zh-CN')"
              > · {{ relativeTime(item.recent_at) }}</time>
            </template>
          </span>
        </button>
        <CourseLibraryMenu
          v-if="'course_id' in item && (item.actions.includes('rename') || item.actions.includes('open_practice') || (item.actions.includes('move') && (folders.length || item.folder_id)))"
          :label="item.display_title"
          :disabled="pending"
        >
          <button
            v-if="item.actions.includes('open_practice')"
            type="button"
            class="practice"
            @click="openPractice(item)"
          >
            课后练习
          </button>
          <button
            v-if="item.actions.includes('rename')"
            type="button"
            @click="begin({ kind: 'rename', course: item })"
          >
            重命名
          </button>
          <button
            v-if="item.actions.includes('move') && folders.length"
            type="button"
            @click="begin({ kind: 'move', course: item })"
          >
            移动到文件夹
          </button>
          <button
            v-if="item.actions.includes('move') && item.folder_id"
            type="button"
            @click="move(item, null)"
          >
            移出文件夹
          </button>
        </CourseLibraryMenu>
      </article>
    </div>
    <div
      class="notice"
      role="status"
    >
      <template v-if="error">
        {{ error }} <button
          type="button"
          @click="load(Boolean(cursor))"
        >
          重试
        </button>
      </template>
      <template v-else-if="waiting">
        正在读取课程…
      </template>
      <template v-else-if="!courses.length && !visibleFolders.length && !folderError">
        <template v-if="filtered">
          没有匹配的结果。<button
            type="button"
            @click="resetFilters"
          >
            清除筛选
          </button>
        </template>
        <template v-else-if="folderId">
          此文件夹还没有课程。
        </template>
        <template v-else>
          {{ scope === 'personal' ? '还没有个人课程。' : '暂无共享课程。' }}
        </template>
      </template>
    </div>
    <button
      v-if="cursor && !waiting && !error"
      ref="more"
      class="more"
      type="button"
      @click="load(true)"
    >
      加载更多
    </button>
  </section>
</template>

<style scoped>
.library { max-width:1140px; margin-inline:auto; padding-bottom:30px; }
.tools { display:flex; align-items:center; justify-content:center; gap:8px; margin-bottom:26px; min-height:38px; color:var(--muted); }
.tools:not(.inside)::before,.tools:not(.inside)::after { content:""; height:1px; background:var(--line); flex:1; margin:0; }
.tools:not(.inside)::before { margin-right:15px; }
.tools:not(.inside)::after { margin-left:15px; }
.tools h2 { flex:1; margin:0; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; font-size:20px; color:var(--ink); }
.tools button,.filter { display:flex; align-items:center; justify-content:center; gap:7px; min-height:34px; min-width:34px; -webkit-tap-highlight-color:transparent; padding:0; border:0; background:none; color:inherit; border-radius:10px; font-size:14px; white-space:nowrap; }
.tools .order > button { line-height:1.55; padding:5px 9px; font-weight:500; font-size:15px; }
.tools svg { width:18px; height:18px; fill:none; stroke:currentColor; stroke-width:1.7; stroke-linecap:round; stroke-linejoin:round; }
.tools button:hover,.filter:hover,.tools [aria-pressed=true],.tools [aria-expanded=true] { background:var(--accent-soft); color:var(--accent); }
.order,.filter { position:relative; }
.options { position:absolute; z-index:4; top:100%; left:0; width:144px; padding:5px; border-radius:14px; background:var(--surface); border:1px solid var(--line); box-shadow:0 6px 20px #12235114; }
.inside .options { left:auto; right:0; }
.options button { width:100%; justify-content:flex-start; }
.options hr { border:0; border-top:1px solid var(--line); }
.filter select { position:absolute; inset:0; width:100%; height:100%; opacity:0; cursor:pointer; }
.filter:focus-within { outline:2px solid var(--accent); }
.searchbox { display:flex; align-items:center; margin-bottom:24px; padding:4px 12px; border:1px solid var(--line); border-radius:13px; background:var(--surface); }
.searchbox:focus-within { border-color:var(--accent); box-shadow:0 0 0 3px var(--accent-soft); }
.searchbox input:focus { outline:none; }
.searchbox input { flex:1; min-width:0; border:none; padding:8px; color:var(--ink); background:transparent; }
.searchbox button,.notice button,.more { background:none; color:var(--accent); border:0; padding:8px; }
.course-cards { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:30px 26px; }
.course-cards > article > button { min-width:0; padding:0; background:none; border:0; color:var(--muted); text-align:left; font-size:13px; border-radius:14px; }
.course-cards article { position:relative; min-width:0; }
.target { outline:3px solid var(--accent); border-radius:14px; }
.feedback { overflow-wrap:anywhere; color:var(--accent); }
.course-card,.folder-card { display:block; width:100%; }
.course-cards .failed { color:#c24937; }
.course-cards .running,.course-cards .queued { color:#315ed1; }
.course-cards .meta,.folder-card > span { display:block; margin:0; padding-left:3px; line-height:1.55; }
.course-cards .course-card:has(.running) :deep(.cover)::after { content:""; position:absolute; bottom:0; left:4%; width:30%; height:3px; background:#3461e8; border-radius:3px; }
.course-cards strong { display:block; margin:12px 30px 4px 3px; font-weight:600; line-height:1.45; color:var(--ink); font-size:16px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.folder-card:hover :deep(.folder-art),.course-cards button:not(:disabled):hover > span:first-child { transform:translateY(-4px); }
.notice,.more { text-align:center; color:var(--muted); }
.notice:not(:empty) { padding:32px 0; }
.more { display:block; margin:16px auto; color:var(--accent); }
@media(max-width:1150px) { .course-cards { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media(max-width:940px) { .course-cards { grid-template-columns:repeat(2,minmax(0,1fr)); gap:20px 14px; } }
@media(max-width:760px) {
  .tools { gap:2px; margin-bottom:17px; flex-wrap:wrap; }
  .tools:not(.inside)::before,.tools:not(.inside)::after { margin:0; }
  .tools button,.filter { padding:0; gap:4px; font-size:13px; min-height:34px; }
  .tools.inside h2 { min-width:55px; }
  .tools .order > button { padding:4px; font-size:13px; }
  .course-cards strong { font-size:14px; margin:8px 22px 4px 1px; }
  .course-cards > article > button { font-size:11px; }
}
</style>
