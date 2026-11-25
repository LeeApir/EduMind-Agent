<script setup lang="ts">
import { ref } from 'vue';
import { rounds, type BinaryLesson } from '../lessons/t131';
import BinaryFrame from './BinaryFrame.vue';
defineProps<{ lesson: BinaryLesson; selectedCase: number | null; fromPractice?: boolean }>();
defineEmits<{back:[]}>();
const trace = ref<number | null>(null);
const frameIndex = ref(0);
const chapters = [
  {id:'knowledge',title:'一、核心知识'}, {id:'examples',title:'二、详细案例'}, {id:'summary',title:'三、小结'}
];
function toggleTrace(i:number) {
  trace.value = trace.value === i ? null : i;
  frameIndex.value = rounds[i]!.end;
}
</script>
<template>
  <section
    class="reading-layout"
    aria-label="二分查找讲义"
  >
    <nav aria-label="讲义目录">
      <strong>讲义目录</strong>
      <a
        v-for="chapter in chapters"
        :key="chapter.id"
        :href="'#binary-'+chapter.id"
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
      <section id="binary-knowledge">
        <h2>{{ chapters[0]!.title }}</h2>
        <h3>1.1 在闭区间里取中点</h3><p>{{ lesson.paragraphs[0] }}</p>
        <h3>1.2 用升序关系排除候选</h3><p>{{ lesson.paragraphs[1] }}</p>
      </section>
      <section id="binary-examples">
        <h2>{{ chapters[1]!.title }}</h2>
        <section
          v-for="(round,i) in rounds"
          :id="'case-'+round.id"
          :key="round.id"
          tabindex="-1"
          class="reading-case"
        >
          <h3>{{ round.question }}</h3><p v-if="i<2">
            {{ lesson.paragraphs[2+i] }}
          </p>
          <p>{{ lesson.frames[round.end]!.note }}</p>
          <pre
            class="code-lines"
            tabindex="0"
          ><code><span
            v-for="(line,k) in lesson.lines.slice(round.lines[0]-1,round.lines[1])"
            :key="k"
            :data-line="k+round.lines[0]"
            :class="{current:selectedCase===i && k+round.lines[0]===lesson.frames[round.end]!.line}"
          ><small aria-hidden="true">{{ k+round.lines[0] }}</small>{{ line }}</span></code></pre>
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
              :frame="lesson.frames[frameIndex]!"
              :values="lesson.values"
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
      <section id="binary-summary">
        <h2>{{ chapters[2]!.title }}</h2><p>{{ lesson.summary }}</p>
        <details id="binary-missing">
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
