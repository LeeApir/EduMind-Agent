<script setup lang="ts">
import { computed,onBeforeUnmount,onMounted,ref,toRef,watch } from 'vue';
import { ensureCatalogSession } from '../api/catalog';
import { cancelOperation,readStored,terminalOperation,writeStored } from '../api/freeCourses';
import { useCourseFeed } from '../composables/useCourseFeed';
const props=defineProps<{courseId:string;courseVersion:number;sceneId:string;sceneVersionId:string;headVersion:number|null}>();
const emit=defineEmits<{adopt:[]}>();
const owner=ref('');const busy=ref(false);const error=ref('');const receipt=ref('');const lastState=ref('');let alive=true;
const observing=computed(()=>Boolean(receipt.value));const {operation,error:feedError,reload}=useCourseFeed(toRef(props,'courseId'),receipt,observing);
const active=computed(()=>Boolean(receipt.value)&&(!operation.value||!terminalOperation(operation.value.state)));
const unknown=computed(()=>Boolean(operation.value?.budget?.usage_unknown||operation.value?.reason_code?.includes('UNKNOWN')));
const key=()=>`edumind:free:revision:${owner.value}:${props.courseId}:${props.courseVersion}:${props.sceneVersionId}`;
watch(()=>operation.value?.state,state=>{if(state)lastState.value=state;});
async function cancel():Promise<void>{if(!receipt.value||busy.value)return;busy.value=true;error.value='';try{const session=await ensureCatalogSession();if(!alive)return;if(session.owner!==owner.value)throw new Error('学习身份已变化。');const storage=`edumind:free:revision-cancel:${owner.value}:${receipt.value}`;const id=readStored<string>(storage)??crypto.randomUUID();writeStored(storage,id);await cancelOperation(props.courseId,receipt.value,session.csrf,id);if(alive)await reload();}catch(failure){if(alive)error.value=failure instanceof Error?failure.message:'停止请求未确认。';}finally{if(alive)busy.value=false;}}
onMounted(async()=>{try{const session=await ensureCatalogSession();if(!alive)return;owner.value=session.owner;const saved=readStored<{receipt?:string;pending?:{operation?:string}}>(key());const previous=saved?.receipt||saved?.pending?.operation;if(typeof previous==='string')receipt.value=previous;}catch{if(alive)error.value='当前学习身份未能读取。';}});
onBeforeUnmount(()=>{alive=false;});
const labels:Record<string,string>={queued:'修订排队中，保留旧版本',running:'正在准备完整替换集合，下游场景就绪前不切换',cancel_requested:'正在停止修订，等待可靠收尾',succeeded:'完整修订集合已就绪',partially_succeeded:'修订未完整提交，保留原版本',failed:'修订失败，保留原版本',cancelled:'修订已停止，保留原版本',timed_out:'修订超时，保留原版本'};
</script>
<template>
  <section
    v-if="receipt"
    class="course-revision"
    aria-label="局部修订"
  >
    <h3>原修订记录</h3>
    <div class="action-row">
      <button
        class="secondary"
        type="button"
        :disabled="busy"
        @click="reload"
      >
        读取修订进度
      </button>
      <button
        v-if="active"
        class="secondary"
        type="button"
        :disabled="busy"
        @click="cancel"
      >
        {{ operation?.state==='cancel_requested' ? '重试停止修订' : '停止这次修订' }}
      </button>
    </div>
    <p
      v-if="error || feedError"
      role="alert"
    >
      {{ error || feedError }}
    </p><p
      v-if="unknown"
      role="alert"
    >
      发送结果或用量待可靠确认，不自动重试，也不开始新的修订。
    </p><p
      v-if="lastState"
      role="status"
    >
      {{ labels[lastState]??'原操作状态待核对' }}
    </p><button
      v-if="operation?.state==='succeeded' && headVersion!==courseVersion"
      class="primary"
      type="button"
      @click="$emit('adopt')"
    >
      确认读取当前最新版本 v{{ headVersion }}
    </button>
  </section>
</template>
