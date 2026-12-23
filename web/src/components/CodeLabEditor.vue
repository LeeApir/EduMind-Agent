<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { LocalRunner, type CodeLanguage, type PublicTest, type RunResult } from '../code-lab/localRunner';

const props = defineProps<{
  language: CodeLanguage;
  starterCode: string;
  description: string;
  tests: PublicTest[];
  hints: string[];
  enabled: boolean;
  teacherTarget?: string;
  teacherNote?: string;
}>();
const runner = new LocalRunner();
const source = ref(props.starterCode);
const input = ref('');
const running = ref(false);
const feedback = ref<{ label: string; result: RunResult; expected?: string }[]>([]);
let operation = 0;
const statuses = {
  result: '运行完成', syntax: '语法错误', runtime: '运行错误', timeout: '运行超时',
  limit: '输出超限', stopped: '已停止', unavailable: '运行环境不可用',
};

async function execute(event: MouseEvent, all: boolean) {
  if (!event.isTrusted || !props.enabled) return;
  const current = ++operation;
  const program = source.value;
  const samples = all ? props.tests.map(test => ({ ...test, label: test.description })) :
    [{ input: input.value, label: '本次输入', expected: undefined }];
  feedback.value = [];
  running.value = true;
  for (const sample of samples) {
    const result = await runner.run(props.language, program, sample.input);
    if (current !== operation) return;
    feedback.value.push({ label: sample.label, result, expected: sample.expected });
    if (result.status === 'stopped' || result.status === 'unavailable') break;
  }
  running.value = false;
}
function reset() {
  ++operation;
  runner.stop();
  source.value = props.starterCode;
  input.value = '';
  feedback.value = [];
  running.value = false;
}
watch(() => props.enabled, enabled => { if (!enabled) reset(); });
onMounted(() => window.addEventListener('pagehide', reset));
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', reset);
  reset();
});
</script>

<template>
  <section
    class="code-lab"
    aria-label="本地编程练习"
  >
    <p
      v-if="description"
      class="description"
    >
      {{ description }}
    </p>
    <label
      id="code-editor"
      :class="{ highlighted: teacherTarget === '#code-editor' }"
    >
      {{ language === 'python' ? 'Python' : 'JavaScript' }} 代码
      <textarea
        v-model="source"
        :readonly="!enabled"
        rows="9"
        maxlength="65536"
        spellcheck="false"
        autocomplete="off"
        autocapitalize="off"
      />
    </label>
    <label
      id="code-input"
      :class="{ highlighted: teacherTarget === '#code-input' }"
    >
      输入文本
      <input
        v-model="input"
        :readonly="!enabled"
        maxlength="65536"
        autocomplete="off"
      >
    </label>
    <div class="buttons">
      <button
        type="button"
        :disabled="!enabled"
        @click="execute($event, false)"
      >
        运行
      </button>
      <button
        type="button"
        :disabled="!enabled || !tests.length"
        @click="execute($event, true)"
      >
        运行公开测试
      </button>
      <button
        type="button"
        :disabled="!running"
        @click="runner.stop()"
      >
        停止
      </button>
      <button
        type="button"
        :disabled="!enabled"
        @click="reset"
      >
        复位
      </button>
      <span
        v-if="running"
        role="status"
      >运行中</span>
    </div>
    <details
      v-if="tests.length"
      id="code-tests"
      :class="{ highlighted: teacherTarget === '#code-tests' }"
    >
      <summary>公开用例（{{ tests.length }}）</summary>
      <dl
        v-for="test in tests"
        :key="test.id"
      >
        <dt>{{ test.description }}</dt>
        <dd>输入 <code>{{ JSON.stringify(test.input) }}</code></dd>
        <dd>预期 <code>{{ JSON.stringify(test.expected) }}</code></dd>
      </dl>
    </details>
    <details
      v-if="hints.length"
      id="code-hints"
      :class="{ highlighted: teacherTarget === '#code-hints' }"
    >
      <summary>提示</summary>
      <ul>
        <li
          v-for="(hint, index) in hints"
          :key="index"
        >
          {{ hint }}
        </li>
      </ul>
    </details>
    <p
      v-if="teacherNote"
      role="status"
    >
      {{ teacherNote }}
    </p>
    <section
      id="code-output"
      aria-label="运行结果"
      aria-live="polite"
      :class="{ highlighted: teacherTarget === '#code-output' }"
    >
      <article
        v-for="({ label, result, expected }, index) in feedback"
        :key="index"
      >
        <strong>{{ label }} · {{ result.status === 'result' && expected !== undefined
          ? result.text === expected ? '通过' : '结果不符' : statuses[result.status] }}</strong>
        <pre v-if="result.status === 'result'">{{ JSON.stringify(result.text) }}</pre>
        <pre v-else-if="result.text">{{ result.text }}</pre>
        <pre v-if="result.output">{{ result.output }}</pre>
      </article>
    </section>
    <small>仅供本地自测。浏览器没有硬性 CPU 或内存配额。</small>
  </section>
</template>

<style scoped>
.code-lab { display: grid; gap: 0.65rem; padding: 1rem; background: #f8fafc; color: #17233a; }
label { display: grid; gap: 0.35rem; }
textarea, input, pre { font: 0.9rem/1.55 ui-monospace, monospace; }
textarea, input { width: 100%; box-sizing: border-box; padding: 0.5rem; border: 1px solid #a7b3c6; border-radius: 0.4rem; }
textarea { resize: vertical; }
.buttons { display: flex; align-items: center; flex-wrap: wrap; gap: 0.5rem; }
button { padding: 0.35rem 0.7rem; }
pre, dd { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0.25rem 0; }
article { border-left: 2px solid #a7b3c6; padding: 0.4rem 0.65rem; }
.description { margin: 0; }
.highlighted { outline: 2px solid #4b56bf; outline-offset: 3px; border-radius: 0.25rem; }
</style>
