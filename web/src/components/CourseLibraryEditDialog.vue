<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId } from 'vue';
import type { Folder, LibraryEdit } from '../api/courseLibrary';
import CourseLibraryFolderArt from './CourseLibraryFolderArt.vue';
import { folderColors, folderIcons } from './courseLibraryAppearance';

const props = defineProps<{ edit: LibraryEdit; folders: Folder[]; pending: boolean; error: string }>();
const emit = defineEmits<{
  close: [];
  save: [value: { name: string; color: string; icon: string | null; folderId: string | null }];
}>();
const heading = useId();
const dialog = ref<HTMLDialogElement>();
const nameInput = ref<HTMLInputElement>();
const initialFolder = 'folder' in props.edit ? props.edit.folder : undefined;
const initialCourse = 'course' in props.edit ? props.edit.course : undefined;
const name = ref(initialFolder?.name ?? initialCourse?.display_title ?? '');
const color = ref(initialFolder?.color ?? folderColors.蓝色);
const icon = ref(initialFolder ? initialFolder.icon : 'folder');
const destination = ref(initialCourse?.folder_id ?? '');
const problem = ref('');
const isFolderEditor = props.edit.kind === 'create' || props.edit.kind === 'edit';
const titles: Record<LibraryEdit['kind'], string> = {
  create: '新建文件夹', edit: '编辑文件夹', delete: '删除文件夹', rename: '重命名课程', move: '移动课程',
};
const trimmed = computed(() => name.value.normalize('NFC').trim());
const submitLabel = computed(() => {
  if (props.pending) return '正在提交…';
  if (props.edit.kind === 'create') return '创建';
  if (props.edit.kind === 'delete') return '删除文件夹';
  if (props.edit.kind === 'move') return destination.value ? '移动' : '移出文件夹';
  return '保存';
});
const canMove = computed(() => (destination.value || null) !== (initialCourse?.folder_id ?? null)
  && (!destination.value || props.folders.some(folder => folder.id === destination.value)));

function close() {
  if (!props.pending) emit('close');
}

function save() {
  if (props.pending || props.edit.kind === 'move' && !canMove.value) return;
  if ((isFolderEditor || props.edit.kind === 'rename')
    && (!trimmed.value || Array.from(trimmed.value).length > 120 || /\p{Cc}/u.test(trimmed.value))) {
    problem.value = '请输入 1–120 个字符的有效名称。';
    nameInput.value?.focus();
    return;
  }
  problem.value = '';
  emit('save', { name: trimmed.value, color: color.value, icon: icon.value, folderId: destination.value || null });
}

onMounted(() => {
  dialog.value?.showModal?.();
  nameInput.value?.select();
});
onBeforeUnmount(() => { dialog.value?.close?.(); });
</script>

<template>
  <dialog
    ref="dialog"
    :aria-labelledby="heading"
    @cancel.prevent="close"
    @click.self="close"
  >
    <form @submit.prevent="save">
      <header>
        <h2 :id="heading">
          {{ titles[edit.kind] }}
        </h2>
        <button
          type="button"
          class="close"
          aria-label="关闭"
          :disabled="pending"
          @click="close"
        >
          ×
        </button>
      </header>
      <fieldset
        class="fields"
        :disabled="pending"
      >
        <div
          v-if="isFolderEditor"
          class="preview"
        >
          <CourseLibraryFolderArt
            :color="color"
            :icon="icon"
            :count="initialFolder?.course_count ?? 0"
          />
          <strong :title="trimmed">{{ trimmed || '文件夹名称' }}</strong>
        </div>
        <label
          v-if="isFolderEditor || edit.kind === 'rename'"
          class="field"
        >
          {{ isFolderEditor ? '文件夹名称' : '课程名称' }}
          <input
            ref="nameInput"
            v-model="name"
            type="text"
            @input="problem = ''"
          >
        </label>
        <template v-if="isFolderEditor">
          <fieldset>
            <legend>颜色</legend>
            <div class="colors">
              <button
                v-for="(tone, label) in folderColors"
                :key="tone"
                type="button"
                :aria-label="label"
                :aria-pressed="tone === color"
                :title="label"
                :style="{ backgroundColor: tone }"
                @click="color = tone"
              >
                <span aria-hidden="true">{{ tone === color ? '✓' : '' }}</span>
              </button>
              <label class="custom-color">
                自定义颜色
                <input
                  v-model="color"
                  type="color"
                  aria-label="自定义颜色"
                >
              </label>
            </div>
          </fieldset>
          <fieldset>
            <legend>图标</legend>
            <div class="icons">
              <button
                v-for="(glyph, key) in folderIcons"
                :key="key"
                type="button"
                :aria-label="glyph.label"
                :aria-pressed="key === icon"
                :title="glyph.label"
                @click="icon = key"
              >
                <svg
                  aria-hidden="true"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.75"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                ><path :d="glyph.path" /></svg>
              </button>
              <button
                type="button"
                :aria-pressed="icon === null"
                @click="icon = null"
              >
                不显示图标
              </button>
            </div>
          </fieldset>
        </template>
        <label
          v-if="edit.kind === 'move'"
          class="field"
        >
          将「{{ initialCourse?.display_title }}」移动到
          <select
            v-model="destination"
            aria-label="目标文件夹"
          >
            <option value="">
              未归类
            </option>
            <option
              v-for="folder in folders"
              :key="folder.id"
              :value="folder.id"
            >
              {{ folder.name }}
            </option>
          </select>
        </label>
        <p v-if="edit.kind === 'delete'">
          删除「{{ initialFolder?.name }}」后，文件夹内的课程将保留在「最近学习」并移为未归类。
        </p>
      </fieldset>
      <p
        v-if="problem || error"
        role="alert"
        class="failure"
      >
        {{ problem || error }}
      </p>
      <footer>
        <button
          type="button"
          :disabled="pending"
          @click="close"
        >
          取消
        </button>
        <button
          type="submit"
          class="primary"
          :class="{ danger: edit.kind === 'delete' }"
          :disabled="pending || edit.kind === 'move' && !canMove"
        >
          {{ submitLabel }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width:min(510px,calc(100% - 24px)); max-height:calc(100dvh - 24px); padding:0; border:1px solid var(--line); border-radius:20px; color:var(--ink); background:var(--surface); box-shadow:0 18px 80px #111b3540; }
dialog::backdrop { background:#141d3766; }
form { display:grid; gap:18px; padding:clamp(16px,4vw,26px); }
header,footer { display:flex; align-items:center; justify-content:space-between; gap:10px; }
h2,p { margin:0; overflow-wrap:anywhere; }
footer { justify-content:flex-end; }
button,select,input[type=text] { min-height:40px; border:1px solid var(--line); border-radius:10px; padding:7px 12px; color:var(--ink); background:var(--surface); }
button:not(:disabled):hover, button[aria-pressed=true] { background:var(--accent-soft,#eef0ff); border-color:var(--accent); }
.primary,.primary:not(:disabled):hover { color:#fff; background:var(--accent); border-color:var(--accent); }
.danger,.danger:not(:disabled):hover { background:#a22538; border-color:#a22538; }
.close { min-width:40px; font-size:20px; }
fieldset { min-width:0; padding:0; border:0; margin:0; }
.fields { display:grid; gap:15px; }
.field { display:grid; gap:6px; min-width:0; overflow-wrap:anywhere; }
.field input,.field select { width:100%; min-width:0; box-sizing:border-box; }
.preview { width:156px; text-align:center; justify-self:center; }
.preview strong { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
legend { margin-bottom:8px; font-weight:600; }
.colors,.icons { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
.colors button { width:34px; min-height:34px; padding:2px; color:#17213a; }
.colors button[aria-pressed=true] { outline:2px solid var(--accent); outline-offset:1px; }
.custom-color { display:flex; align-items:center; gap:6px; color:var(--muted); }
input[type=color] { width:38px; height:34px; padding:1px; border:1px solid var(--line); border-radius:6px; background:var(--surface); }
.icons button { display:grid; place-items:center; min-width:40px; padding:5px 8px; }
.icons svg { width:20px; height:20px; }
.failure { color:#a22538; }
</style>
