<script setup lang="ts">
import { defineAsyncComponent, onMounted, ref } from "vue";
import { ensureCatalogSession, loadProductMode } from "./api/catalog";
import WorkspaceShell from "./components/WorkspaceShell.vue";
import WorkspaceState from "./components/WorkspaceState.vue";
import { readStored, writeStored } from "./api/freeCourses";
import { planFor } from './lessons/registry';
import CourseOutline from "./components/CourseOutline.vue";
import DemoCourse from "./components/DemoCourse.vue";
import CourseWorkspace from "./components/CourseWorkspace.vue";
import LearningHome from "./components/LearningHome.vue";
import ModelSettings from './components/ModelSettings.vue';
import LearningHistory from './components/LearningHistory.vue';
import ProfileMastery from './components/ProfileMastery.vue';
import GraphPaths from './components/GraphPaths.vue';
import CatalogPage from "./components/CatalogPage.vue";

const DynamicApp = defineAsyncComponent(() => import("./App.vue"));
const page = ref("learning");
const opened = ref(new Set(["learning"]));
const owner = ref("");
const demoTopic = ref("");
const resumeDemo = ref(false);
const catalogCourseActive = ref(false);
const legacyCourseActive = ref(false);
function openDemo(topic: string, resume = false): void {
  demoTopic.value = topic;
  resumeDemo.value = resume;
  navigate('demo');
}
const goalSuggestion=ref('');
function suggestGoal(value:string):void{goalSuggestion.value=value;navigate('learning');}
const settingsReturn = ref("learning");
function navigate(value: string): void { if (["connections","preferences"].includes(value) && !["connections","preferences"].includes(page.value)) settingsReturn.value=page.value; page.value = value; opened.value.add(value); persist(); }
function persist(): void { if (owner.value) writeStored(`edumind:free:location:${owner.value}`, { page: page.value, course: selectedCourse.value, operation: selectedOperation.value, version: selectedVersion.value, scene: selectedScene.value,outlineAutoEnter:outlineAutoEnter.value,returnPage:settingsReturn.value,demoTopic:demoTopic.value }); }
const mode = ref<"catalog_only" | "dynamic" | "">("");
const error = ref("");
const resumeCue = ref(true);
const selectedCourse = ref("");
const outlineAutoEnter=ref(true);
function manageCourse(course:string,operation:string):void{if(selectedCourse.value!==course){selectedVersion.value=1;selectedScene.value='';}selectedCourse.value=course;selectedOperation.value=operation;outlineAutoEnter.value=false;navigate('outline');}
function restoreAt(course:string,version:number,scene:string,operation:string):void{resumeCue.value=false;const old=readStored<{version:number;scene:string;scroll?:number;visited?:string[];tutorQuestion?:string}>(`edumind:free:reading:${owner.value}:${course}`);const same=old?.version===version&&old.scene===scene;writeStored(`edumind:free:reading:${owner.value}:${course}`,{version,scene,following:false,scroll:same?old.scroll??0:0,visited:same?old.visited??[]:[],tutorQuestion:same?old.tutorQuestion??'':''});selectedCourse.value=course;selectedOperation.value=operation;selectedVersion.value=version;selectedScene.value=scene;outlineAutoEnter.value=false;navigate('course');}
const selectedOperation = ref("");
const selectedVersion = ref(1); const selectedScene = ref("");
function learn(version: number, scene: string): void { selectedVersion.value = version; selectedScene.value = scene; navigate("course"); }
function openClassroom(course: string, operation: string, resume = false): void {
  const plan = planFor(course);
  if (!plan) return;
  resumeCue.value = resume;
  selectedCourse.value = plan.course;
  selectedOperation.value = operation;
  learn(plan.version, plan.scene);
}
function setOperation(id: string): void { selectedOperation.value = id; persist(); }
function openCourse(course: string, operation: string): void {
  resumeCue.value = true;
  selectedCourse.value = course; selectedOperation.value = operation;outlineAutoEnter.value=true;selectedVersion.value=1;selectedScene.value='';
  const saved = readStored<{version:number;scene:string}>(`edumind:free:reading:${owner.value}:${course}`);
  if (saved && Number.isInteger(saved.version) && saved.version>0 && typeof saved.scene==='string' && saved.scene) { selectedVersion.value=saved.version;selectedScene.value=saved.scene;navigate('course'); } else navigate('outline');
}
function position(version: number, scene: string): void { selectedVersion.value=version;selectedScene.value=scene;persist(); }
async function load(): Promise<void> {
  error.value = "";
  try {
    const runtime = await loadProductMode(); const session = await ensureCatalogSession(); if (owner.value && owner.value !== session.owner) { selectedCourse.value='';selectedOperation.value='';selectedScene.value='';page.value='learning'; }
    owner.value = session.owner;
    const saved = readStored<{page:string;course:string;operation:string;version:number;scene:string;outlineAutoEnter?:boolean;returnPage?:string;demoTopic?:string}>(`edumind:free:location:${owner.value}`);
    if(saved?.page==='graph'||saved?.page==='profile'||saved?.page==='history'||saved?.page==='connections'||saved?.page==='preferences'){page.value=saved.page;opened.value.add(saved.page);selectedCourse.value=typeof saved.course==='string'?saved.course:'';selectedOperation.value=typeof saved.operation==='string'?saved.operation:'';selectedVersion.value=Number.isInteger(saved.version)&&saved.version>0?saved.version:1;selectedScene.value=typeof saved.scene==='string'?saved.scene:'';}
    if (saved && ['outline','course'].includes(saved.page) && typeof saved.course === 'string' && typeof saved.operation === 'string') { selectedCourse.value=saved.course; selectedOperation.value=saved.operation; selectedVersion.value=Number.isInteger(saved.version) && saved.version>0 ? saved.version:1; selectedScene.value=typeof saved.scene==='string'?saved.scene:''; page.value=saved.page==='course' && !selectedScene.value?'outline':saved.page; }
    if(saved){outlineAutoEnter.value=saved.outlineAutoEnter!==false;if(typeof saved.returnPage==='string'&&['learning','outline','course','graph','profile','history','catalog','demo'].includes(saved.returnPage))settingsReturn.value=saved.returnPage;}
    if (saved?.page === 'demo' && saved.demoTopic) {
      demoTopic.value = saved.demoTopic;
      resumeDemo.value = true;
      page.value = 'demo';
    }
    mode.value = runtime;
  }
  catch { error.value = "无法读取课程入口，请重试。"; }
}
onMounted(load);
</script>

<template>
  <WorkspaceShell
    :page="['outline','course','demo'].includes(page) ? 'learning' : page"
    :focus-key="page"
    :dynamic="mode === 'dynamic'"
    :compact-lesson="page === 'demo' && ['stack', 'head'].includes(demoTopic)"
    :course-active="['outline','course','demo'].includes(page)
      || (page === 'catalog' && catalogCourseActive)
      || (page === 'legacy' && legacyCourseActive)"
    @navigate="navigate"
  >
    <WorkspaceState
      v-if="!mode"
      :kind="error ? 'error' : 'loading'"
      :detail="error || '正在读取课程入口。'"
      :retry="Boolean(error)"
      @retry="load"
    />
    <template v-else>
      <section v-show="['connections','preferences'].includes(page)">
        <ModelSettings
          v-if="opened.has('connections') || opened.has('preferences')"
          :active="['connections','preferences'].includes(page)"
          :initial-panel="page==='preferences'?'preferences':'overview'"
          :course-id="selectedCourse"
          :operation-id="selectedOperation"
          @close="navigate(settingsReturn)"
        />
      </section>
      <section v-show="page === 'learning'">
        <LearningHome
          :active="page === 'learning'"
          :mode="mode"
          :suggested-goal="goalSuggestion"
          @clear-suggestion="goalSuggestion = ''"
          @open="openCourse"
          @classroom="openClassroom"
          @manage="manageCourse"
          @catalog="navigate('catalog')"
          @history="navigate('history')"
          @demo="openDemo"
        />
      </section>
      <CourseOutline
        v-if="page === 'outline' && selectedCourse"
        :key="selectedCourse"
        :course-id="selectedCourse"
        :operation-id="selectedOperation"
        :auto-enter="outlineAutoEnter"
        :mode="mode"
        @learn="learn"
        @operation="setOperation"
        @back="navigate('learning')"
      />
      <template v-if="page === 'course' && selectedCourse">
        <CourseWorkspace
          :key="selectedCourse"
          :mode="mode"
          :course-id="selectedCourse"
          :resume-cue="resumeCue"
          :initial-version="selectedVersion"
          :initial-scene="selectedScene"
          :operation-id="selectedOperation"
          @outline="manageCourse(selectedCourse,selectedOperation)"
          @home="navigate('learning')"
          @position="position"
          @operation="setOperation"
        />
      </template>
      <DemoCourse
        v-if="page === 'demo' && demoTopic"
        :key="demoTopic"
        :topic="demoTopic"
        :owner="owner"
        :resume="resumeDemo"
        @home="navigate('learning')"
      />
      <LearningHistory
        v-if="page === 'history'"
        @restore="restoreAt"
        @manage="manageCourse"
        @catalog="navigate('catalog')"
      />
      <ProfileMastery
        v-if="page === 'profile'"
        :course-id="selectedCourse"
      />
      <GraphPaths
        v-if="page === 'graph'"
        :course-id="selectedCourse"
        :course-version="selectedVersion"
        @goal="suggestGoal"
        @catalog="navigate('catalog')"
      />
      <section v-show="page === 'catalog'">
        <CatalogPage
          v-if="opened.has('catalog')"
          @course-active="catalogCourseActive = $event"
        />
      </section>
      <section v-show="page === 'legacy'">
        <DynamicApp
          v-if="opened.has('legacy') && mode === 'dynamic'"
          @course-active="legacyCourseActive = $event"
        />
      </section>
    </template>
  </WorkspaceShell>
</template>
