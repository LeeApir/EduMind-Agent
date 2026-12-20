import { mount,flushPromises } from '@vue/test-utils';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import Feedback from '../src/components/CourseFeedback.vue';
import Revision from '../src/components/CourseRevision.vue';
import type { SceneBlock } from '../src/api/freeCourses';
const fixture=vi.hoisted(()=>({owner:'owner',posts:[] as {path:string;init:RequestInit}[],feedback:'pending',operation:'queued',head:1,fail:false}));
vi.mock('../src/api/catalog',()=>({ensureCatalogSession:vi.fn(async()=>({owner:fixture.owner,csrf:'csrf'}))}));
class Stream{static instances:Stream[]=[];closed=false;listeners=new Map<string,EventListener>();onerror:((e:Event)=>void)|null=null;constructor(readonly url:string){Stream.instances.push(this);}addEventListener(t:string,f:EventListener){this.listeners.set(t,f);}close(){this.closed=true;}send(seq=2){this.listeners.get('progress')?.(new MessageEvent('progress',{data:JSON.stringify({schema_version:'free-course-events-v1',operation_id:'rev',seq,type:'progress'})}));}}
const binding={courseId:'c',courseVersion:1,sceneId:'s',sceneVersionId:'sv'};
const blocks:SceneBlock[]=[{kind:'text',anchor_id:'intro',markdown:'正文'},{kind:'exercise',anchor_id:'quiz',exercise_id:'e',exercise_version_id:'ev',question:'题组',items:[{question_id:'q1',question:'第一个题目',input_type:'short_text'},{question_id:'q2',question:'第二个题目',input_type:'short_text'}]}];
const props={...binding,headVersion:1,mode:'dynamic' as const,generationActive:false,sceneTitles:{s:'当前场景',s2:'下游场景'}};
function json(value:unknown){return new Response(JSON.stringify(value));}
beforeEach(()=>{sessionStorage.clear();fixture.owner='owner';fixture.posts=[];fixture.feedback='pending';fixture.operation='queued';fixture.head=1;fixture.fail=false;Stream.instances=[];vi.stubGlobal('EventSource',Stream);
  vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{
    if(init.method==='POST'){fixture.posts.push({path,init});if(fixture.fail)throw new Error('网络结果未确认');if(path.includes('/feedback'))return json({feedback_id:'f'});if(path.endsWith('/cancel')){fixture.operation='cancelled';return json({state:'cancel_requested'});}return json({course_id:'c',operation_id:'rev'});}
    if(path.includes('/feedback/'))return json({feedback_id:'f',binding:{course_version:1,scene_id:'s',scene_version_id:'sv'},anchor_id:'quiz',description:'题目[q1]：这里可能有误',status:fixture.feedback,reason_code:null});
    if(path.includes('/impact?'))return json({course_id:'c',base_head_version:1,kind:'revise_scene',affected_scene_ids:['s','s2'],requires_outline_adjustment:false,max_attempts:13,max_seconds:600,impact_digest:'a'.repeat(64)});
    if(path.includes('/operations/'))return json({course_id:'c',operation_id:'rev',kind:'revise_scene',state:fixture.operation,last_event_id:fixture.operation==='queued'?1:3,clarification_questions:[],steps:[{scene_id:'s2',step_key:'scene:s2',state:'pending',reason_code:null}],budget:{usage_unknown:false}});
    return json({course_id:'c',original_goal:'原目标',course_kind:'ai_draft',endorsement:'unendorsed',head:{course_id:'c',version:fixture.head,plan_id:'p',complete:false,node_links:[],scenes:[{scene_id:'s',title:'当前场景',scene_version_id:'sv'}]}});
  }));
});afterEach(()=>vi.unstubAllGlobals());
async function click(w:ReturnType<typeof mount>,label:string){await w.findAll('button').find(b=>b.text()===label)!.trigger('click');await flushPromises();}
function seedRevision(){sessionStorage.setItem('edumind:free:revision:owner:c:1:sv',JSON.stringify({receipt:'rev'}));}
describe('bound content feedback and atomic revision UI',()=>{
  it('reports an exact question as pending, refreshes authoritative confirmation without a model call',async()=>{
    const w=mount(Feedback,{props:{...binding,blocks}});await flushPromises();await w.get('select').setValue(JSON.stringify(['quiz','q1']));await w.get('textarea').setValue('这里可能有误');await w.get('form').trigger('submit');await flushPromises();
    expect(JSON.parse(String(fixture.posts[0]!.init.body))).toEqual({course_version:1,scene_id:'s',scene_version_id:'sv',anchor_id:'quiz',exercise_id:'e',exercise_version_id:'ev',description:'题目[q1]：这里可能有误'});expect(w.text()).toContain('已提交 · 待核对');fixture.feedback='confirmed';await click(w,'读取反馈处置');expect(w.text()).toContain('已确认 · 按规则处置');expect(w.emitted('confirmed')).toHaveLength(1);expect(fixture.posts).toHaveLength(1);w.unmount();
  });
  it('retains original feedback request across failure/refresh and does not duplicate submission',async()=>{
    fixture.fail=true;let w=mount(Feedback,{props:{...binding,blocks}});await flushPromises();await w.get('textarea').setValue('保留问题');await w.get('form').trigger('submit');await flushPromises();const request=fixture.posts[0]!.init;w.unmount();fixture.fail=false;w=mount(Feedback,{props:{...binding,blocks}});await flushPromises();expect(fixture.posts).toHaveLength(1);await click(w,'确认原反馈请求');expect(fixture.posts[1]!.init.headers).toEqual(request.headers);expect(fixture.posts[1]!.init.body).toBe(request.body);w.unmount();
  });
  it('does not offer a new revision without a historical receipt',async()=>{
    const w=mount(Revision,{props});await flushPromises();expect(w.find('section').exists()).toBe(false);expect(fixture.posts).toHaveLength(0);w.unmount();
  });
  it('restores the original operation with GET and adopts latest only explicitly',async()=>{
    seedRevision();const w=mount(Revision,{props});await flushPromises();expect(fixture.posts).toHaveLength(0);
    fixture.operation='running';Stream.instances.at(-1)!.send();await flushPromises();expect(w.text()).toContain('下游场景就绪前不切换');
    fixture.operation='succeeded';fixture.head=2;Stream.instances.at(-1)!.send(4);await flushPromises();await w.setProps({headVersion:2});
    expect(w.emitted('adopt')).toBeUndefined();await click(w,'确认读取当前最新版本 v2');expect(w.emitted('adopt')).toHaveLength(1);w.unmount();
  });
  it.each(['failed','cancelled'])('keeps original version when operation is %s',async state=>{
    seedRevision();fixture.operation=state;const w=mount(Revision,{props});await flushPromises();expect(w.text()).toContain('保留原版本');expect(w.emitted('adopt')).toBeUndefined();expect(fixture.posts).toHaveLength(0);w.unmount();
  });
  it('stops only the historical operation',async()=>{
    seedRevision();const w=mount(Revision,{props});await flushPromises();await click(w,'停止这次修订');expect(fixture.posts.map(p=>p.path)).toEqual(['/api/free-courses/c/operations/rev/cancel']);expect(w.text()).toContain('修订已停止');w.unmount();
  });
});
