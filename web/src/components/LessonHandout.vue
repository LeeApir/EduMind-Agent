<script setup lang="ts">
import { computed, ref } from 'vue';
import type { ClassroomLesson } from '../lessons/registry';
import StackFrame from './StackFrame.vue';
import BinaryFrame from './BinaryFrame.vue';
const props = defineProps<{ lesson: ClassroomLesson; selectedCase: string | null; fromPractice?: boolean; compact?: boolean }>();
defineEmits<{back:[]}>();
const trace = ref<number | null>(null);
const frameIndex = ref(0);
const chapters = [
  {id:'knowledge',title:'一、核心知识'}, {id:'examples',title:'二、详细案例'}, {id:'summary',title:'三、小结'}
];
const cases = computed(() => props.lesson.plan.cases.map(example => {
  const { frames, lines, paragraphs } = props.lesson;
  const callLine = example.call ? frames[example.frame]!.line : undefined;
  const start = example.lines[0];
  const listing = lines.slice(start - 1, example.lines[1]).map((source, i) => ({ number: start + i, source }));
  const paragraph = example.paragraph === undefined ? '' : paragraphs[example.paragraph] ?? '';
  // The source has one paragraph for the last two stack operations.
  const nextOperation = example.call ? paragraph.indexOf('帧 f4') : -1;
  return {
    ...example,
    callLine,
    callSource: callLine === undefined ? undefined : lines[callLine - 1],
    listing,
    description: nextOperation < 0 ? paragraph
      : example.id === 'pop' ? paragraph.slice(0, nextOperation) : paragraph.slice(nextOperation),
  };
}));
function jumpToChapter(id: string) {
  const heading = document.getElementById(props.lesson.kind + '-' + id);
  heading?.focus({ preventScroll: true });
  heading?.scrollIntoView?.({ block: 'start' });
}
function toggleTrace(i:number) {
  trace.value = trace.value === i ? null : i;
  frameIndex.value = props.lesson.plan.cases[i]!.frame;
}
</script>
<template>
  <section
    class="reading-layout"
    :class="{ 'reading-layout--compact': compact }"
    :aria-label="lesson.plan.title+'讲义'"
  >
    <nav aria-label="讲义目录">
      <strong>讲义目录</strong>
      <a
        v-for="chapter in chapters"
        :key="chapter.id"
        :href="'#'+lesson.kind+'-'+chapter.id"
        @click.prevent="jumpToChapter(chapter.id)"
      >{{ chapter.title }}</a>
    </nav>
    <article>
      <button
        v-if="!compact"
        class="secondary"
        type="button"
        @click="$emit('back')"
      >
        {{ fromPractice ? '返回随堂练习' : '返回课堂' }}
      </button>
      <section
        :id="lesson.kind+'-knowledge'"
        tabindex="-1"
      >
        <h2>{{ chapters[0]!.title }}</h2>
        <template v-if="lesson.kind==='stack'">
          <h3>1.1 从一摞盘子理解后进先出</h3>
          <p>{{ lesson.plan.cues.slice(0,3).map(cue => cue.say).join('') }}</p>
          <h3>1.2 栈顶、入栈和出栈</h3>
          <p>{{ lesson.plan.cues.slice(3,6).map(cue => cue.say).join('') }}</p>
          <p>{{ lesson.paragraphs[1] }}</p>
          <details class="reading-faq">
            <summary>怎么知道哪个值是栈顶？</summary><p>{{ lesson.paragraphs[0] }}</p>
          </details>
          <details class="reading-faq">
            <summary>空栈和满栈时，会发生什么？</summary><p>{{ lesson.paragraphs[2] }}</p>
          </details>
        </template>
        <template v-else>
          <h3>1.1 在闭区间里取中点</h3><p>{{ lesson.paragraphs[0] }}</p>
          <h3>1.2 用升序关系排除候选</h3><p>{{ lesson.paragraphs[1] }}</p>
        </template>
      </section>
      <section
        :id="lesson.kind+'-examples'"
        tabindex="-1"
      >
        <h2>{{ chapters[1]!.title }}</h2>
        <section
          v-for="(example,i) in cases"
          :id="'case-'+example.id"
          :key="example.id"
          tabindex="-1"
          class="reading-case"
        >
          <h3>{{ example.question }}</h3>
          <p v-if="example.description">
            {{ example.description }}
          </p>
          <p v-if="lesson.kind !== 'stack'">
            {{ lesson.frames[example.frame]!.note }}
          </p>
          <details
            v-if="lesson.kind === 'stack' && example.id === 'pop'"
            class="reading-faq"
          >
            <summary>为什么数组里还留着 8？</summary>
            <p><code>pop()</code> 减少 <code>count</code>，再把旧栈顶的值写给调用者。<code>data[1]</code> 仍存着 8。此时 <code>count</code> 等于 1，只有下标 0 属于栈。</p>
          </details>
          <div class="reading-code">
            <div
              v-if="lesson.kind === 'stack'"
              class="code-title"
            >
              <strong>{{ example.call ?? '初始化与入栈' }}</strong>
              <small>C · {{ example.callLine ? 'L'+example.callLine : 'L'+example.lines.join('–') }}</small>
            </div>
            <pre
              class="code-lines"
              tabindex="0"
            ><code><span
              v-for="line in example.listing"
              :key="line.number"
              :data-line="line.number"
              :class="{current:selectedCase===example.id && example.highlights.includes(line.number)}"
            ><small aria-hidden="true">{{ line.number }}</small>{{ line.source }}</span><template v-if="example.callLine"><span aria-hidden="true"><small>⋮</small></span><span
              :data-line="example.callLine"
              :class="{current:selectedCase===example.id}"
            ><small aria-hidden="true">{{ example.callLine }}</small>{{ example.callSource }}</span></template></code></pre>
          </div>
          <button
            class="secondary"
            :class="{ 'trace-link': compact }"
            type="button"
            :aria-expanded="trace===i"
            @click="toggleTrace(i)"
          >
            {{ trace===i ? '收起逐帧演示' : '查看逐帧演示' }}
          </button>
          <div
            v-if="trace===i"
            class="trace"
            aria-label="讲义逐帧演示"
          >
            <BinaryFrame
              v-if="lesson.kind==='binary'"
              :frame="lesson.frames[frameIndex]!"
              :values="lesson.values"
            />
            <StackFrame
              v-else
              :frame="lesson.frames[frameIndex]!"
            />
            <p>{{ lesson.frames[frameIndex]!.note }}</p>
            <pre tabindex="0"><code>L{{ lesson.frames[frameIndex]!.line }}  {{ lesson.lines[lesson.frames[frameIndex]!.line-1]?.trim() }}</code></pre>
            <div class="action-row">
              <button
                type="button"
                class="secondary"
                :disabled="frameIndex===0"
                @click="frameIndex--"
              >
                上一帧
              </button>
              <button
                type="button"
                class="secondary"
                :disabled="frameIndex===lesson.frames.length-1"
                @click="frameIndex++"
              >
                下一帧
              </button>
              <button
                type="button"
                class="secondary"
                @click="frameIndex=0"
              >
                重置
              </button>
            </div>
          </div>
        </section>
        <p v-if="lesson.kind==='stack'">
          {{ lesson.paragraphs[5] }}
        </p>
        <details><summary>查看完整 C 程序</summary><pre tabindex="0"><code>{{ lesson.lines.join('\n') }}</code></pre></details>
      </section>
      <section
        :id="lesson.kind+'-summary'"
        tabindex="-1"
      >
        <h2>{{ chapters[2]!.title }}</h2><p>{{ lesson.summary }}</p>
        <details
          v-if="lesson.kind!=='stack'"
          id="binary-missing"
        >
          <summary>找不到目标或有重复值时怎么办？</summary><p>{{ lesson.paragraphs[4] }}</p>
        </details>
      </section>
    </article>
  </section>
</template>
<style scoped>
.reading-layout{display:grid;grid-template-columns:minmax(145px,200px) minmax(0,1fr);gap:18px;align-items:start}
nav,article{background:white;border:1px solid #d6e0ea;border-radius:12px;padding:18px;min-width:0}
nav{display:grid;gap:12px;position:sticky;top:12px}nav a,summary{color:#2458a3}summary{cursor:pointer}
article p{line-height:1.85;max-width:70ch}.reading-case{scroll-margin:16px;padding-bottom:18px}
pre{color:#173452;background:#f2f5f9;border-radius:7px;overflow:auto;padding:12px}
.code-lines span{display:block}.code-lines small{display:inline-block;width:3ch;color:#627187;user-select:none}
.current{background:#d1e4ff;font-weight:700}.trace{margin-top:12px}
@media(max-width:850px){.reading-layout{grid-template-columns:1fr}nav{position:static;display:flex;flex-wrap:wrap}}

.reading-layout--compact nav,.reading-layout--compact article { border-color:var(--line); border-radius:14px; }
.reading-layout--compact nav { top:119px; padding:14px 9px; gap:5px; }
.reading-layout--compact nav strong { padding:4px 10px 11px; color:var(--muted); font-size:13px; font-weight:620; }
.reading-layout--compact nav a {
  padding:9px;
  border-radius:8px;
  color:var(--ink);
  font-size:14px;
  line-height:1.45;
  text-decoration:none;
}
.reading-layout--compact nav a:hover { background:var(--canvas); color:var(--accent); }
.reading-layout--compact article { padding:clamp(20px,4vw,48px); }
.reading-layout--compact article p { margin:8px 0 14px; max-width:none; }
.reading-layout--compact article > section,.reading-layout--compact .reading-case { scroll-margin-top:126px; }
.reading-layout--compact article > section + section { border-top:1px solid var(--line); margin-top:37px; padding-top:28px; }
.reading-layout--compact h2 { margin:0; font-size:25px; font-weight:720; letter-spacing:-.025em; }
.reading-layout--compact h3 { margin:24px 0 6px; font-size:18px; font-weight:680; }
.reading-layout--compact .reading-case { padding-bottom:0; }
.reading-layout--compact .reading-case + .reading-case { margin-top:24px; }
.reading-layout--compact article > section:focus,.reading-layout--compact .reading-case:focus { outline:2px solid #a9b7f4; outline-offset:7px; border-radius:4px; }
.reading-layout--compact .reading-faq { padding-top:8px; }
.reading-layout--compact .reading-faq p { margin:4px 0 0; padding:8px 12px; background:var(--canvas); border-inline-start:3px solid var(--line); color:var(--muted); }
.reading-layout--compact summary,.reading-layout--compact .trace-link { font-size:14px; color:var(--accent); }
.reading-layout--compact .reading-code { margin-top:12px; border-radius:9px; overflow:hidden; background:#1d293f; color:#f2f5ff; }
.reading-layout--compact .code-title { display:flex; justify-content:space-between; align-items:center; padding:10px 13px; border-bottom:1px solid #3a4862; }
.reading-layout--compact .code-title small { color:#c3cee4; }
.reading-layout--compact .code-lines { margin:0; padding:9px 0; border-radius:0; background:transparent; color:inherit; font-size:12px; line-height:1.65; }
.reading-layout--compact .code-lines span { padding:0 11px; min-width:max-content; }
.reading-layout--compact .code-lines small { width:18px; margin-right:11px; text-align:right; color:#adbada; font:inherit; }
.reading-layout--compact .current { background:#344a7c; color:#fff2bb; box-shadow:inset 3px 0 #a9bdff; font-weight:inherit; }
.reading-layout--compact .trace-link { min-height:0; padding:8px 0 0; border:0; border-radius:0; }
.reading-layout--compact .trace-link::before { content:""; margin-right:6px; border:4px solid transparent; border-left-color:currentColor; border-right:0; }
.reading-layout--compact .trace-link[aria-expanded=true]::before { transform:rotate(90deg); }
.reading-layout--compact .trace-link:hover { text-decoration:underline; }
@media(min-width:851px) { .reading-layout--compact { grid-template-columns:214px minmax(0,1fr); gap:16px; } }
</style>
