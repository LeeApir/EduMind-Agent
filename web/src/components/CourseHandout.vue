<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue';
import { requestHandout, type Handout } from '../api/courseGenerationJobs';
import { ensureCatalogSession } from '../api/catalog';
import { readStored, writeStored } from '../api/freeCourses';

const props = defineProps<{ course: string; owner: string; title: string }>();
const response = shallowRef<Handout>();
const draft = computed(() => response.value?.draft);
const busy = ref(false);
const problem = ref(false);
const abort = new AbortController();
let timer: ReturnType<typeof setTimeout>;
const slot = 'edumind:handout:retry:' + props.owner + ':' + props.course;
let key = readStored<string>(slot) ?? '';
const chapters = computed(() => ['一、核心知识', '二、详细案例', '三、小结与思考',
  ...(draft.value?.reading.length ? ['拓展阅读'] : [])]);
const active = ref(0);
const paper = ref<HTMLElement>();
function jump(index: number) {
  const heading = paper.value?.querySelectorAll('h2')[index];
  heading?.focus({ preventScroll: true });
  heading?.scrollIntoView({ block: 'start' });
  active.value = index;
}
function track() {
  const el = paper.value;
  if (!el) return;
  const top = el.getBoundingClientRect().top;
  el.querySelectorAll('h2').forEach((h, i) => {
    if (h.getBoundingClientRect().top <= top + 65) active.value = i;
  });
}
async function load(retry = false) {
  if (busy.value) return;
  clearTimeout(timer);
  busy.value = true;
  problem.value = false;
  try {
    let command;
    if (retry) {
      const identity = await ensureCatalogSession();
      if (identity.owner !== props.owner || abort.signal.aborted) throw new Error('Session changed');
      key ||= crypto.randomUUID();
      writeStored(slot, key);
      command = { csrf: identity.csrf, key };
    }
    const latest = await requestHandout(props.course, abort.signal, command);
    if (abort.signal.aborted) return;
    response.value = latest;
    if (retry || latest.status !== 'failed') {
      key = '';
      writeStored(slot, null);
    }
    if (['waiting', 'queued', 'running'].includes(latest.status)) timer = setTimeout(load, 1200);
  } catch {
    problem.value = true;
  } finally {
    busy.value = false;
  }
}
onMounted(() => load());
onBeforeUnmount(() => { clearTimeout(timer); abort.abort(); });
</script>

<template>
  <section
    v-if="draft"
    class="handout"
    aria-label="课程讲义"
  >
    <nav aria-label="讲义目录">
      <strong>讲义目录</strong>
      <button
        v-for="(label, i) in chapters"
        :key="label"
        type="button"
        :aria-current="active === i ? 'location' : undefined"
        @click="jump(i)"
      >
        {{ label }}
      </button>
    </nav>
    <article
      ref="paper"
      tabindex="0"
      @scroll="track"
    >
      <div class="measure">
        <small>课程讲义 · AI 草稿</small>
        <h1>{{ title }}</h1>
        <h2 tabindex="-1">
          {{ chapters[0] }}
        </h2>
        <section
          v-for="(item, i) in draft.core"
          :key="i"
        >
          <h3><span>1.{{ i + 1 }}</span> {{ item.title }}</h3>
          <p
            v-for="(paragraph, j) in item.paragraphs"
            :key="j"
          >
            {{ paragraph }}
          </p>
        </section>
        <h2 tabindex="-1">
          {{ chapters[1] }}
        </h2>
        <p v-if="!draft.cases.length">
          本课暂无可核对的独立案例。
        </p>
        <section
          v-for="(item, i) in draft.cases"
          :key="item.outlineId"
        >
          <h3><span>2.{{ i + 1 }}</span> {{ item.question }}</h3>
          <p>正在准备课堂材料，可先阅读其他章节。</p>
        </section>
        <h2 tabindex="-1">
          {{ chapters[2] }}
        </h2>
        <h3><span>3.1</span> 本节小结</h3>
        <p>{{ draft.summary }}</p>
        <h3><span>3.2</span> 思考题</h3>
        <blockquote>{{ draft.reflection.question }}</blockquote>
        <details>
          <summary>思考提示</summary>
          <p>{{ draft.reflection.hint }}</p>
        </details>
        <details>
          <summary>参考分析</summary>
          <p>{{ draft.reflection.analysis }}</p>
        </details>
        <template v-if="draft.reading.length">
          <h2 tabindex="-1">
            拓展阅读
          </h2>
          <section
            v-for="source in draft.reading"
            :key="source.location"
          >
            <h3>{{ source.title }}</h3>
            <p>{{ source.extension }}</p>
            <small>{{ source.location }}</small>
          </section>
        </template>
      </div>
    </article>
  </section>
  <section
    v-else
    class="pending"
    role="status"
  >
    <template v-if="problem">
      无法读取讲义，请检查连接或登录身份。
      <button
        class="secondary"
        @click="load()"
      >
        重新读取
      </button>
    </template>
    <template v-else-if="response?.status === 'failed'">
      {{ response.error === 'BUDGET' ? '本课剩余额度不足，无法生成讲义。' :
        response.error === 'UNKNOWN_RESULT' ? '讲义请求中断，结果未知。重试会占用新的请求额度。' : '讲义生成失败，课堂进度已保留。' }}
      <button
        v-if="response.retry_available"
        class="secondary"
        :disabled="busy"
        @click="load(true)"
      >
        重试讲义
      </button>
    </template>
    <template v-else-if="response?.status === 'unavailable'">
      本课暂无讲义。
    </template>
    <template v-else>
      正在准备讲义，你可以先回课堂学习。
    </template>
  </section>
</template>

<style scoped>
.handout { display: grid; grid-template-columns: 215px minmax(0,1fr); flex: 1; min-height: 0; background: white; border-top: 1px solid var(--line); color: #203149; }
.pending { margin: auto; padding: 32px; display: grid; gap: 16px; justify-items: center; }
nav { padding: 32px 14px; background: #f6f8fc; border-right: 1px solid var(--line); overflow: auto; }
nav strong { display: block; margin: 0 14px 18px; color: #576882; font-size: 13px; }
nav button { display: block; width: 100%; padding: 13px; border: 0; border-left: 3px solid transparent; text-align: left; color: inherit; background: transparent; cursor: pointer; }
nav button:hover, nav button[aria-current] { color: var(--accent-dark); background: var(--accent-soft); border-color: var(--accent); }
article { overflow: auto; overscroll-behavior: contain; overflow-wrap: anywhere; }
.measure { max-width: 49rem; padding: 42px clamp(20px,4vw,56px) 45vh; margin: auto; }
small { color: #576882; font-size: 13px; }
h1,h2 { font-family: "Songti SC","Noto Serif CJK SC",serif; letter-spacing: .02em; }
h1 { font-size: clamp(26px,3vw,34px); margin: 12px 0 32px; }
h2 { margin: 42px 0 16px; padding-bottom: 12px; border-bottom: 1px solid var(--line); font-size: 24px; scroll-margin-top: 24px; }
h3 { font-size: 18px; margin: 26px 0 12px; }
h3 span { color: var(--accent); font: 600 15px ui-monospace,monospace; margin-right: 6px; }
p,blockquote { font-size: 16px; line-height: 1.95; margin: 12px 0; white-space: pre-wrap; }
blockquote { border-left: 3px solid var(--accent); background: #f6f8fc; padding: 16px 20px; }
details { border-bottom: 1px solid var(--line); padding: 14px 0; }
summary { cursor: pointer; color: var(--accent-dark); font-weight: 600; }
@media (max-width: 760px) {
  .handout { grid-template-columns: minmax(0,1fr); grid-template-rows: auto minmax(0,1fr); }
  nav { display: flex; padding: 0; }
  nav strong { display: none; }
  nav button { flex: 1 0 auto; width: auto; white-space: nowrap; padding: 12px 8px; border-left: 0; border-bottom: 2px solid transparent; font-size: 13px; }
  .measure { padding-top: 22px; }
}
</style>
