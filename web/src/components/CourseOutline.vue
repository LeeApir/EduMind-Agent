<script setup lang="ts">
import { computed, onBeforeUnmount, ref, toRef, watch } from 'vue';
import { ensureCatalogSession } from '../api/catalog';
import { cancelOperation, readStored, terminalOperation, writeStored } from '../api/freeCourses';
import { useCourseFeed } from '../composables/useCourseFeed';
import WorkspaceState from './WorkspaceState.vue';
const props = withDefaults(defineProps<{ displayTitle?: string; courseId: string; operationId: string; mode: 'catalog_only' | 'dynamic'; active?: boolean;autoEnter?:boolean }>(), { active: true,autoEnter:true });
const emit = defineEmits<{ learn: [version: number, scene: string]; back: [] }>();
const active = computed(() => props.active !== false);
const { course, operation, owner, error, loading, reload } = useCourseFeed(toRef(props,'courseId'),toRef(props,'operationId'),active);
const busy = ref(false); const commandError = ref(''); let autoEntered = false; let alive = true; onBeforeUnmount(() => { alive = false; });
const running = computed(() => operation.value && !terminalOperation(operation.value.state));
const unknown = computed(() => Boolean(operation.value?.budget?.usage_unknown || operation.value?.reason_code?.includes('UNKNOWN')));
const firstReady = computed(() => course.value?.head?.scenes.find(s => s.scene_version_id !== null));
const archivedScope = computed(() => operation.value?.execution_mode === 'finite_stack_foreground'
  && operation.value.state === 'awaiting_clarification'
  && operation.value.reason_code === 'STACK_SCOPE_ARCHIVED');
const labels: Record<string,string> = { queued:'等待生成',running:'正在生成',cancel_requested:'正在停止，等待可靠收尾',succeeded:'生成已完成',partially_succeeded:'部分内容就绪',awaiting_clarification:'需要补充目标',failed:'生成未完成',cancelled:'已停止',timed_out:'本次操作已超时',pending:'等待生成',blocked_dependency:'等待前置场景',ready:'可学习',invalidated:'已失效' };
const operationLabel = computed(() => operation.value?.execution_mode && operation.value.state === 'failed' ? '生成已停止' : operation.value ? labels[operation.value.state] : '只读恢复，未发现本机操作记录');
watch([firstReady,error], () => {
  if (props.autoEnter && active.value && firstReady.value && course.value?.head && !error.value && !autoEntered) { autoEntered = true; emit('learn',course.value.head.version,firstReady.value.scene_id); }
});
watch(() => props.courseId, () => { autoEntered = false; });
async function cancel(): Promise<void> {
  if (busy.value || !owner.value) return;
  busy.value = true; commandError.value = '';
  const cid = props.courseId; const oid = props.operationId; const originalOwner = owner.value;
  try {
    const session = await ensureCatalogSession(); if (!alive) return; if (session.owner !== originalOwner) throw new Error('学习身份已变化，请重新打开课程。');
    const signature = JSON.stringify({cid,oid,body:{kind:'cancel'}}); const storageKey = `edumind:free:command:${session.owner}:${cid}`;
    let saved = readStored<{signature:string;key:string}>(storageKey);
    if (!saved || saved.signature !== signature) saved = {signature,key:crypto.randomUUID()}; writeStored(storageKey,saved);
    await cancelOperation(cid,oid,session.csrf,saved.key);
    if (alive && cid === props.courseId && oid === props.operationId) await reload();
  } catch (failure) { commandError.value = failure instanceof Error ? failure.message : '请求结果未确认，请重试同一请求。'; }
  finally { busy.value = false; }
}
</script>
<template>
  <main class="page-view outline-page">
    <button
      class="secondary"
      type="button"
      @click="$emit('back')"
    >
      ← 返回学习目标
    </button>
    <WorkspaceState
      v-if="loading"
      kind="loading"
      detail="正在读取原课程与原操作，没有重新生成。"
    />
    <WorkspaceState
      v-if="error"
      kind="error"
      :detail="error"
      retry
      @retry="reload"
    />
    <template v-if="course">
      <p class="page-eyebrow">
        {{ archivedScope ? '已审核的目标范围' : '为这一次学习组织内容' }}
      </p><h1>{{ displayTitle || course.original_goal }}</h1>
      <span
        v-if="!archivedScope"
        class="badge warning"
      >AI 生成草稿 · 未签核，内容可能有误</span>
      <section
        v-if="archivedScope"
        class="surface"
        aria-labelledby="archived-scope-title"
      >
        <h2 id="archived-scope-title">
          当前支持范围
        </h2>
        <p
          v-for="question in operation?.clarification_questions"
          :key="question"
        >
          {{ question }}
        </p>
        <p>可返回学习目标修改输入。修改目标不会自动生成课程。</p>
      </section>
      <div
        v-else
        class="outline-grid"
      >
        <section class="surface">
          <div class="section-heading">
            <h2>你的课程大纲</h2>
          </div>
          <p>{{ course.head?.scenes.length ?? 0 }} 个教学场景 · {{ course.code_language === 'c' ? 'C 语言' : '未指定代码语言' }} · {{ course.head ? `v${course.head.version}` : '结构尚未就绪' }}</p>
          <ol class="outline-list">
            <li
              v-for="scene in course.head?.scenes"
              :key="scene.scene_id"
            >
              <strong>{{ scene.title }}</strong><span class="badge">{{ scene.scene_version_id ? '可学习' : labels[operation?.steps.find(s => s.scene_id === scene.scene_id)?.state ?? 'pending'] || '等待生成' }}</span>
            </li>
          </ol>
          <WorkspaceState
            v-if="!course.head"
            kind="empty"
            detail="大纲还未就绪，保留原目标并等待当前操作。"
          />
        </section>
        <aside class="surface">
          <h2>这次学习的起点</h2><blockquote>{{ course.original_goal }}</blockquote><p>原始目标由你提供；未提供的学情保持未知。图谱未关联不会阻止课程。</p>
          <p role="status">
            {{ operationLabel }}
          </p>
          <p
            v-if="unknown"
            role="alert"
          >
            调用结果或用量待确认，后续发送已暂停；保留已有内容，不自动重试。
          </p>
          <p v-if="operation?.budget">
            尝试已用 {{ operation.budget.attempts_used ?? '未知' }} · 剩余 {{ operation.budget.attempts_remaining ?? '未知' }}
          </p>
          <p v-if="operation?.execution_mode">
            本次开发课程由独立授权的前台步骤生成，不自动调用模型。停止页面操作只阻止课程写入；在途前台请求仍需单独停止。
          </p>
          <p>
            课程生成暂停。可以查看已有内容和停止旧操作。
          </p>
          <div class="action-row">
            <button
              v-if="firstReady && course.head"
              class="primary"
              type="button"
              @click="$emit('learn',course.head.version,firstReady.scene_id)"
            >
              进入已就绪场景 →
            </button><button
              class="secondary"
              type="button"
              :disabled="loading"
              @click="reload"
            >
              重新读取进度
            </button><button
              v-if="running"
              class="secondary"
              type="button"
              :disabled="busy || (operation?.state === 'cancel_requested' && Boolean(operation.execution_mode))"
              @click="cancel"
            >
              {{ operation?.state === 'cancel_requested' && !operation.execution_mode ? '重试停止' : '停止当前生成' }}
            </button>
          </div>
          <section v-if="operation?.state === 'awaiting_clarification' && operation.clarification_questions.length">
            <h3>原澄清问题</h3>
            <ul>
              <li
                v-for="question in operation.clarification_questions"
                :key="question"
              >
                {{ question }}
              </li>
            </ul>
          </section>
          <p
            v-if="commandError"
            role="alert"
          >
            {{ commandError }}
          </p>
        </aside>
      </div>
    </template>
  </main>
</template>
