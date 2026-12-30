<script setup lang="ts">
import { ref } from 'vue';
import { capture, decrypt, encrypt, inventory, label, restore, undoRestore, type Snapshot } from '../lessons/historyResume';

const tab = crypto.randomUUID();
const source = ref('');
const course = ref('');
const job = ref('');
const exportPassword = ref('');
const inventoryText = ref('');
const file = ref<File>();
const importPassword = ref('');
const operation = ref('');
const snapshot = ref<Snapshot>();
const selected = ref<number[]>([]);
const busy = ref(false);
const status = ref('');
const error = ref('');
const restored = ref(false);
const missing = ref<string[]>([]);

async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  status.value = '';
  error.value = '';
  try { await action(); }
  catch (failure) {
    error.value = failure instanceof Error && failure.name === 'Error'
      ? failure.message
      : '无法读取或写入快照。请核对密码、来源和浏览器存储后重试。';
  } finally { busy.value = false; }
}

function exportPosition() {
  return run(async () => {
    const value = capture(source.value.trim(), course.value.trim(), job.value.trim(), tab);
    missing.value = value.missing;
    const protectedFile = await encrypt(value, exportPassword.value);
    const checked = await decrypt(protectedFile, exportPassword.value);
    const result = await inventory(checked);
    inventoryText.value = JSON.stringify(result, null, 2);
    const url = URL.createObjectURL(new Blob([protectedFile], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `续学位置-${result.course}-${result.tab}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    exportPassword.value = '';
    status.value = '加密快照已校验并下载。';
  });
}

function choose(event: Event) {
  file.value = (event.currentTarget as HTMLInputElement).files?.[0];
  snapshot.value = undefined;
  selected.value = [];
  restored.value = false;
  missing.value = [];
}

function preview() {
  return run(async () => {
    if (!file.value) throw new Error('请选择加密快照。');
    snapshot.value = await decrypt(await file.value.text(), importPassword.value);
    missing.value = snapshot.value.missing;
    selected.value = [];
    importPassword.value = '';
    status.value = '请选择要恢复的位置。';
  });
}

function apply() {
  return run(async () => {
    if (!snapshot.value) return;
    const count = await restore(snapshot.value, operation.value.trim(), selected.value);
    restored.value = true;
    status.value = count ? `已恢复 ${count} 处位置。` : '所选位置已存在。';
  });
}

function undo() {
  return run(async () => {
    if (!snapshot.value) return;
    await undoRestore(snapshot.value, operation.value.trim());
    restored.value = false;
    status.value = '已撤回本次写入。';
  });
}
</script>

<template>
  <article class="workspace-shell resume-layout">
    <main class="resume-page">
      <h1>本机续学位置</h1>
      <p>请在原学习标签页暂停播放或滚动后导出。恢复标签页位置时，请在要继续学习的同一个标签页操作。</p>
      <div class="resume-grid">
        <form
          class="resume-card"
          @submit.prevent="exportPosition"
        >
          <h2>导出快照</h2>
          <label for="source">旧身份 UUID</label><input
            id="source"
            v-model="source"
            required
          >
          <label for="course">课程 UUID</label><input
            id="course"
            v-model="course"
            required
          >
          <label for="job">生成任务 UUID（如有）</label><input
            id="job"
            v-model="job"
          >
          <label for="export-password">快照密码</label>
          <input
            id="export-password"
            v-model="exportPassword"
            type="password"
            autocomplete="new-password"
            required
          >
          <button
            class="primary"
            type="submit"
            :disabled="busy"
          >
            加密并下载
          </button>
          <label
            v-if="inventoryText"
            for="inventory"
          >清单条目</label>
          <textarea
            v-if="inventoryText"
            id="inventory"
            v-model="inventoryText"
            readonly
            rows="7"
          />
        </form>
        <div class="resume-card">
          <h2>恢复快照</h2>
          <form @submit.prevent="preview">
            <label for="snapshot">加密快照</label><input
              id="snapshot"
              type="file"
              accept=".json"
              @change="choose"
            >
            <label for="import-password">解密密码</label>
            <input
              id="import-password"
              v-model="importPassword"
              type="password"
              autocomplete="off"
            >
            <button
              class="secondary"
              type="submit"
              :disabled="busy || !file"
            >
              预览位置
            </button>
          </form>
          <form
            v-if="snapshot"
            @submit.prevent="apply"
          >
            <fieldset>
              <legend>选择需要恢复的位置</legend>
              <label
                v-for="(entry, index) in snapshot.entries"
                :key="index"
                class="entry"
              >
                <input
                  v-model="selected"
                  type="checkbox"
                  :value="index"
                >
                {{ label[entry.kind] }} {{ entry.scene }}
              </label>
            </fieldset>
            <label for="operation">已确认的绑定操作 UUID</label>
            <input
              id="operation"
              v-model="operation"
              required
            >
            <button
              class="primary"
              type="submit"
              :disabled="busy || !selected.length"
            >
              恢复所选位置
            </button>
            <button
              class="secondary"
              type="button"
              :disabled="busy || !operation"
              @click="undo"
            >
              撤回本次恢复
            </button>
            <a
              v-if="restored"
              class="secondary"
              :href="'/courses/' + snapshot.course + '/reading?resume=1'"
            >打开课程讲义</a>
            <a
              v-if="restored"
              class="secondary"
              :href="'/courses/' + snapshot.course + '/classroom?resume=1'"
            >打开课堂</a>
          </form>
        </div>
      </div>
      <p
        v-if="status"
        role="status"
      >
        {{ status }}
      </p>
      <p
        v-if="error"
        role="alert"
      >
        {{ error }}
      </p>
      <p
        v-if="missing.length"
        role="status"
      >
        本机续学位置未保存：{{ missing.join('、') }}。
      </p>
    </main>
  </article>
</template>

<style scoped>
.resume-layout { display:block; }
.resume-page { max-width:980px; margin:auto; padding:24px; }
.resume-page h1,.resume-page h2 { margin-top:0; }
.resume-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:20px; align-items:start; }
.resume-card { border:1px solid var(--line); background:var(--surface); border-radius:12px; padding:22px; }
form,fieldset { display:grid; gap:8px; }
form + form { margin-top:18px; }
input:not([type=checkbox]),textarea { min-width:0; width:100%; padding:8px; border:1px solid var(--line); border-radius:7px; }
.entry { display:flex; align-items:center; gap:8px; }
[role=alert] { color:#a12626; }
@media(max-width:670px) { .resume-grid { grid-template-columns:1fr; } }
</style>
