import { mount,flushPromises } from '@vue/test-utils';
import { afterEach,beforeEach,describe,expect,it,vi } from 'vitest';
import Tutor from '../src/components/CourseTutor.vue';
const state=vi.hoisted(()=>({owner:'owner',status:'queued',posts:[] as {path:string;init:RequestInit}[],fail:false,unknown:false}));
vi.mock('../src/api/catalog',()=>({ensureCatalogSession:vi.fn(async()=>({owner:state.owner,csrf:'csrf'}))}));
class Stream{static instances:Stream[]=[];closed=false;listeners=new Map<string,EventListener>();onerror:((event:Event)=>void)|null=null;constructor(readonly url:string){Stream.instances.push(this);}addEventListener(t:string,f:EventListener){this.listeners.set(t,f);}close(){this.closed=true;}send(type='tutor_ready'){this.listeners.get(type)?.(new MessageEvent(type,{data:JSON.stringify({schema_version:'free-course-events-v1',operation_id:'op',seq:3,type})}));}}
const props={courseId:'c',courseVersion:1,sceneId:'s',sceneVersionId:'sv',headVersion:1,mode:'dynamic' as const,generationActive:false,modelValue:'请再解释一次'};
function json(value:unknown){return new Response(JSON.stringify(value));}
beforeEach(()=>{sessionStorage.clear();Stream.instances=[];state.owner='owner';state.status='queued';state.posts=[];state.fail=false;state.unknown=false;vi.stubGlobal('EventSource',Stream);
  vi.stubGlobal('fetch',vi.fn(async(path:string,init:RequestInit={})=>{
    if(init.method==='POST'){state.posts.push({path,init});if(state.fail)throw new Error('网络结果未知');if(path.endsWith('/cancel')){state.status='cancelled';return json({state:'cancel_requested'});}return json({operation_id:'op',turn_id:'turn'});}
    if(path.includes('/tutor-turns/'))return json({turn_id:'turn',operation_id:'op',binding:{course_version:1,scene_id:'s',scene_version_id:'sv'},message:'请再解释一次',status:state.status,markdown:['ready','invalidated'].includes(state.status)?'<script>补充解释</script>':null,anchor_refs:[],reason_code:null});
    if(path.includes('/operations/'))return json({course_id:'c',operation_id:'op',kind:'tutor_turn',state:state.status==='ready'?'succeeded':state.status==='invalidated'?'succeeded':state.status,last_event_id:state.status==='queued'?1:4,clarification_questions:[],steps:[],budget:{usage_unknown:state.unknown}});
    return json({course_id:'c',original_goal:'目标',course_kind:'ai_draft',endorsement:'unendorsed',head:{course_id:'c',version:1,plan_id:'p',complete:true,node_links:[],scenes:[{scene_id:'s',title:'当前场景',scene_version_id:'sv'}]}});
  }));
});afterEach(()=>vi.unstubAllGlobals());
async function click(w:ReturnType<typeof mount>,text:string){await w.findAll('button').find(b=>b.text()===text)!.trigger('click');await flushPromises();}
function seedTurn(){sessionStorage.setItem('edumind:free:tutor:owner:c:1:sv',JSON.stringify({receipt:{operation_id:'op',turn_id:'turn'},history:[{operation_id:'op',turn_id:'turn'}]}));}
describe('historical tutor panel',()=>{
  it('keeps retired tutor records readable and exposes no new send in dynamic mode',async()=>{
    seedTurn();const w=mount(Tutor,{props});await flushPromises();
    expect(w.text()).toContain('历史导师问答可继续读取或停止');expect(w.text()).not.toContain('发送本次提问');
    expect(w.find('form').exists()).toBe(false);expect(state.posts).toHaveLength(0);
    await click(w,'停止本次提问');expect(state.posts.map(p=>p.path)).toEqual(['/api/free-courses/c/operations/op/cancel']);w.unmount();
  });
  it('handles durable tutor_ready, escapes reply and closes its wait on leaving',async()=>{
    seedTurn();const w=mount(Tutor,{props});await flushPromises();state.status='ready';Stream.instances[0]!.send();await flushPromises();expect(w.text()).toContain('AI 补充解释');expect(w.find('script').exists()).toBe(false);expect(w.text()).toContain('补充解释');expect(state.posts).toHaveLength(0);w.unmount();expect(Stream.instances[0]!.closed).toBe(true);
  });
  it('refreshes known receipts with GET only and hides invalidated historical replies',async()=>{
    seedTurn();state.status='ready';const w=mount(Tutor,{props});await flushPromises();expect(w.text()).toContain('AI 补充解释');state.status='invalidated';await click(w,'重新读取本次提问');expect(w.text()).toContain('已隐藏旧回复');expect(w.text()).not.toContain('<script>补充解释</script>');expect(state.posts).toHaveLength(0);w.unmount();
  });
  it('preserves unknown historical requests without recreating them',async()=>{
    sessionStorage.setItem('edumind:free:tutor:owner:c:1:sv',JSON.stringify({pending:{key:'original',body:{course_version:1,scene_version_id:'sv',message:'原问题'}}}));
    const w=mount(Tutor,{props});await flushPromises();expect(w.text()).not.toContain('确认原提问请求');expect(state.posts).toHaveLength(0);w.unmount();
  });
  it('blocks cancelling after a changed identity',async()=>{
    seedTurn();const w=mount(Tutor,{props});await flushPromises();state.owner='other';await click(w,'停止本次提问');expect(w.text()).toContain('身份已变化');expect(state.posts).toHaveLength(0);w.unmount();
  });
});
