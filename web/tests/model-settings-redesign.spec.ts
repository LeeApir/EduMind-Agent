import { workspaceRouter } from './helpers/workspace-router';
import { mount,flushPromises } from '@vue/test-utils';
import { beforeEach,afterEach,describe,it,expect,vi } from 'vitest';
import Page from '../src/components/ModelSettings.vue';
import Product from '../src/ProductApp.vue';
const fixture=vi.hoisted(()=>({owner:'owner',writes:[] as {url:string;body:Record<string,unknown>}[],prefsFail:false,cacheFail:false,connectionsFail:false}));
vi.mock('../src/api/catalog',async original=>({...await original<typeof import('../src/api/catalog')>(),ensureCatalogSession:vi.fn(async()=>({owner:fixture.owner,csrf:'csrf'}))}));
const id='00000000-0000-4000-8000-000000000001';
const connection={id,provider_type:'openai-compatible',display_name:'测试云端连接',base_url:'https://provider.example/v1',is_local:false,enabled:true,config_version:1,credential_mode:'persistent',credential_state:'present',credential_expires_at:'2030-01-01T00:00:00Z'};
const capabilities={streaming:true,structured_output:null,tool_calling:null,vision:false,embedding:null,tts:false,asr:false,source:'declared',version:'caps-v1'};
let conn=structuredClone(connection);let pref={task_profile:'default',version:1,route:{connection_id:id,config_version:1,model_id:'test-model',data_categories:['learning_goal']},fallbacks:[],state:'available'};
function json(v:unknown,status=200){return new Response(JSON.stringify(v),{status});}
beforeEach(()=>{sessionStorage.clear();fixture.owner='owner';fixture.writes=[];fixture.prefsFail=false;fixture.cacheFail=false;fixture.connectionsFail=false;conn=structuredClone(connection);pref={task_profile:'default',version:1,route:{connection_id:id,config_version:1,model_id:'test-model',data_categories:['learning_goal']},fallbacks:[],state:'available'};
 vi.stubGlobal('fetch',vi.fn(async(url:string,init:RequestInit={})=>{
 if(init.method&&init.method!=='GET'){const body=JSON.parse(String(init.body??'{}'));fixture.writes.push({url,body});if(url==='/api/providers/connections/'+id&&init.method==='PATCH'){conn={...conn,...body,config_version:2};delete (conn as Record<string,unknown>).secret;return json(conn);}if(url==='/api/model-preferences/default'&&init.method==='PUT'){pref={...pref,version:2,route:body.route,fallbacks:body.fallbacks};return json(pref);}throw new Error('No real probe or generation authorized');}
 if(url==='/api/runtime')return json({mode:'catalog_only'});
 if(url==='/api/providers/connections')return fixture.connectionsFail?json({code:'UNRECOGNIZED',message:'TEST_ONLY_SECRET'},503):json({items:fixture.owner==='owner'?[conn]:[]});
 if(url.includes('/models'))return fixture.cacheFail?json({},503):json({connection_id:id,config_version:conn.config_version,models:[{id:'test-model',capabilities}],refreshed_at:'2026-10-23T00:00:00Z'});
 if(url==='/api/model-preferences')return fixture.prefsFail?json({},503):json({preferences:fixture.owner==='owner'?[pref]:[]});
 if(url.includes('/operations/'))return json({course_id:'c',operation_id:'op',kind:'create',state:'running',last_event_id:1,clarification_questions:[],steps:[],budget:{usage_unknown:false}});
 if(url==='/api/auth/session')return json({user:{id:fixture.owner,is_guest:false,identifier:'Lee'},csrf_token:'csrf'});
 if(url.startsWith('/api/free-courses?'))return json({items:[],next_cursor:null});if(url==='/api/catalog')return json({status:'not_ready',releases:[]});return json({},404);
 }));});afterEach(()=>vi.unstubAllGlobals());
async function click(w:ReturnType<typeof mount>,name:string){await w.findAll('button').find(b=>b.text()===name)!.trigger('click');await flushPromises();}
describe('model settings redesign',()=>{
 it('keeps configured, cached declared capabilities, unsupported flags and independent validation distinct without writes',async()=>{const w=mount(Page,{props:{courseId:'c',operationId:'op'}});await flushPromises();expect(w.text()).toContain('已配置并启用');expect(w.text()).toContain('服务声明，未作独立验证');expect(w.text()).toContain('不支持');expect(w.text()).toContain('这里修改设置不替换它的配置');expect(w.findAll('h1')).toHaveLength(1);expect(w.findAll('main')).toHaveLength(1);expect(fixture.writes).toHaveLength(0);w.unmount();});
 it('never labels failed preference reads as defaults or disabled fallback',async()=>{fixture.prefsFail=true;const w=mount(Page);await flushPromises();const section=w.get('[aria-label="已保存模型档位"]');expect(section.text()).toContain('已保存选择未读到');expect(section.text()).toContain('尚未读到回退设置');expect(section.text()).not.toContain('沿用服务端默认');expect(section.text()).not.toContain('未启用用户回退');expect(fixture.writes).toHaveLength(0);w.unmount();});
 it('clears secret inputs when hiding the connection editor, retaining nonsecret unsaved fields',async()=>{const w=mount(Page);await flushPromises();await click(w,'管理连接与凭据');await w.get('#provider-name').setValue('尚未保存的连接名称');await w.get('#provider-key').setValue('TEST_ONLY_SECRET');await click(w,'管理档位与数据去向');expect((w.get('#provider-key').element as HTMLInputElement).value).toBe('');expect((w.get('#provider-name').element as HTMLInputElement).value).toBe('尚未保存的连接名称');expect(fixture.writes).toHaveLength(0);for(let i=0;i<sessionStorage.length;i++)expect(sessionStorage.getItem(sessionStorage.key(i)!)).not.toContain('TEST_ONLY_SECRET');w.unmount();});
 it('hides no stale owner data after identity changes and never echoes server error details',async()=>{const w=mount(Page);await flushPromises();fixture.owner='other';await click(w,'重新读取设置概览');expect(w.get('[aria-label="连接配置概览"]').text()).not.toContain('测试云端连接');fixture.connectionsFail=true;await click(w,'重新读取设置概览');expect(w.text()).toContain('连接记录未能读取');expect(w.text()).not.toContain('TEST_ONLY_SECRET');expect(fixture.writes).toHaveLength(0);w.unmount();});
 it('saves existing connection metadata without probing or changing the running operation',async()=>{const w=mount(Page,{props:{courseId:'c',operationId:'op'}});await flushPromises();await click(w,'管理连接与凭据');await w.get('#provider-name').setValue('重命名连接');await w.get('.provider-form').trigger('submit');await flushPromises();expect(fixture.writes).toHaveLength(1);expect(fixture.writes[0]!.url).toBe('/api/providers/connections/'+id);expect(fixture.writes[0]!.body.secret).toBeUndefined();await click(w,'设置概览');expect(w.text()).toContain('进行中');expect(w.text()).toContain('重命名连接');expect(fixture.writes).toHaveLength(1);w.unmount();});
 it('preserves explicit preference consent and sends no implicit fallback or generation command',async()=>{const w=mount(Page);await flushPromises();await click(w,'管理档位与数据去向');const scope=w.get('.preferences-desk');await scope.get('.preferences-consent input').setValue(true);await scope.get('form').trigger('submit');await flushPromises();expect(fixture.writes).toHaveLength(1);expect(fixture.writes[0]!.url).toBe('/api/model-preferences/default');expect(fixture.writes[0]!.body).toMatchObject({consent_accepted:true,fallbacks:[]});w.unmount();});
 it('keeps cache failures separate from missing model availability and clears credentials when page is inactive',async()=>{fixture.cacheFail=true;const w=mount(Page);await flushPromises();expect(w.text()).toContain('缓存型号未能读取');await click(w,'管理连接与凭据');await w.get('#provider-key').setValue('TEST_ONLY_SECRET');await w.setProps({active:false});await flushPromises();expect((w.get('#provider-key').element as HTMLInputElement).value).toBe('');expect(fixture.writes).toHaveLength(0);w.unmount();});
 it('returns to the originating course URL after settings refresh', async () => {
  const path = '/courses/c/reading';
  const router = await workspaceRouter(path);
  const options = { global: { plugins: [router], stubs: {
    LearningHome: { template: '<h1>首页</h1>' },
    BasicSettings: { template: '<div><h1>模型设置</h1><button @click="$emit(\'close\')">返回原页面</button></div>' },
  } } };
  let w = mount(Product, options);
  await flushPromises();
  await click(w, '设置');
  expect(router.currentRoute.value.path).toBe('/settings/models');
  w.unmount();
  const refreshed = await workspaceRouter('/settings/models');
  w = mount(Product, { global: { ...options.global, plugins: [refreshed] } });
  await flushPromises();
  expect(w.text()).toContain('模型设置');
  await click(w, '返回原页面');
  expect(refreshed.currentRoute.value.path).toBe(path);
  expect(fixture.writes).toHaveLength(0);
  w.unmount();
 });
});
