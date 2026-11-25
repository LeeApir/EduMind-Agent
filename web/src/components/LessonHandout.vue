<script setup lang="ts">
import { ref } from 'vue';
import type { ClassroomLesson } from '../lessons/registry';
import StackFrame from './StackFrame.vue';
import BinaryFrame from './BinaryFrame.vue';
const props = defineProps<{ lesson: ClassroomLesson; selectedCase: string | null; fromPractice?: boolean }>();
defineEmits<{back:[]}>();
const trace = ref<number | null>(null);
const frameIndex = ref(0);
const chapters = [
  {id:'knowledge',title:'一、核心知识'}, {id:'examples',title:'二、详细案例'}, {id:'summary',title:'三、小结'}
];
function toggleTrace(i:number) {
  trace.value = trace.value === i ? null : i;
  frameIndex.value = props.lesson.plan.cases[i]!.frame;
}
</script>
<template>
  <section
    class="reading-layout"
    :aria-label="lesson.plan.title+'讲义'"
  >
    <nav aria-label="讲义目录">
      <strong>讲义目录</strong>
      <a
        v-for="chapter in chapters"
        :key="chapter.id"
        :href="'#'+lesson.kind+'-'+chapter.id"
      >{{ chapter.title }}</a>
    </nav>
    <article>
      <button
        class="secondary"
        type="button"
        @click="$emit('back')"
      >
        {{ fromPractice ? '返回随堂练习' : '返回课堂' }}
      </button>
      <section :id="lesson.kind+'-knowledge'">
        <h2>{{ chapters[0]!.title }}</h2>
        <template v-if="lesson.kind==='stack'">
          <h3>1.1 从一摞盘子认识栈</h3>
          <p>{{ lesson.plan.cues.slice(0,3).map(cue => cue.say).join('') }}</p>
          <p>{{ lesson.paragraphs[0] }}</p>
          <h3>1.2 在栈顶入栈和出栈</h3>
          <p>{{ lesson.plan.cues.slice(3,6).map(cue => cue.say).join('') }}</p>
          <p>{{ lesson.paragraphs[1] }}</p>
          <details><summary>栈满或栈空时会怎样？</summary><p>{{ lesson.paragraphs[2] }}</p></details>
        </template>
        <template v-else>
          <h3>1.1 在闭区间里取中点</h3><p>{{ lesson.paragraphs[0] }}</p>
          <h3>1.2 用升序关系排除候选</h3><p>{{ lesson.paragraphs[1] }}</p>
        </template>
      </section>
      <section :id="lesson.kind+'-examples'">
        <h2>{{ chapters[1]!.title }}</h2>
        <section
          v-for="(example,i) in lesson.plan.cases"
          :id="'case-'+example.id"
          :key="example.id"
          tabindex="-1"
          class="reading-case"
        >
          <h3>{{ example.question }}</h3><p v-if="example.paragraph !== undefined">
            {{ lesson.paragraphs[example.paragraph] }}
          </p>
          <p>{{ lesson.frames[example.frame]!.note }}</p>
          <pre
            class="code-lines"
            tabindex="0"
          ><code><span
            v-for="(line,k) in lesson.lines.slice(example.lines[0]-1,example.lines[1])"
            :key="k"
            :data-line="k+example.lines[0]"
            :class="{current:selectedCase===example.id && example.highlights.includes(k+example.lines[0])}"
          ><small aria-hidden="true">{{ k+example.lines[0] }}</small>{{ line }}</span></code></pre>
          <button
            class="secondary"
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
        <details><summary>查看完整 C 程序</summary><pre tabindex="0"><code>{{ lesson.lines.join('\n') }}</code></pre></details>
      </section>
      <section :id="lesson.kind+'-summary'">
        <h2>{{ chapters[2]!.title }}</h2><p>{{ lesson.summary }}</p>
        <p v-if="lesson.kind==='stack'">
          {{ lesson.paragraphs[5] }}
        </p>
        <details
          v-else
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
</style>
