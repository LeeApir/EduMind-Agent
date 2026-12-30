const $=s=>document.querySelector(s)
const esc=s=>String(s).replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[x])
const examples=['用一个具体例子讲清银行家算法的安全性检查','用图示演示怎样在单链表头部插入节点','从零开始理解进程和线程，有什么区别？']
const lessons=[
 ['旋律的构成：音乐如何展开','音乐基础','旋律的构成','music',1,9],
 ['进程与线程的区别','操作系统','进程与线程','process',0,9],
 ['单链表头插法微课','数据结构','从指针到链表','nodes',2,8],
 ['死锁与银行家算法','操作系统','银行家算法','matrix',3,10],
 ['二分查找','基础算法','如何折半查找？','search',5,6],
 ['函数的极值与导数','高等数学','导数的几何意义','plot',4,12],
 ['栈与后进先出','数据结构','栈的基本操作','stack',1,7],
 ['计算机网络入门','计算机网络','网络拓扑结构','graph',2,9],
 ['二叉树的遍历','数据结构','遍历的顺序','graph',0,8],
 ['循环队列的实现','数据结构','队列与指针','nodes',5,7],
 ['有序数组的查找','数据结构','有序数组','search',3,6],
 ['链表的删除与反转','数据结构','单链表的节点','nodes',1,8],
 ['函数与图像','考研数学','函数图像','plot',0,9],
 ['高阶导数','考研数学','高阶导数','plot',2,7],
 ['矩阵与线性变换','考研数学','线性变换','plot',4,11],
 ['多线程与同步','操作系统','线程与共享内存','process',2,9],
 ['快速排序的思想','算法设计','划分与递归','search',0,8],
 ['路由选择算法','计算机网络','路由选择','graph',3,7],
 ['音色的物理特性','音乐基础','音色与波形','music',4,6],
 ['连续函数','高等数学','连续的直觉','plot',1,7],
 ['图的深度优先搜索','图论','深度优先搜索','graph',5,11],
 ['调用栈与递归','程序设计','调用栈','stack',3,5],
 ['链式存储结构','程序设计','链式存储','nodes',0,6],
 ['计算机网络入门','计算机网络','网络结构','graph',2,8],
 ['操作系统的内存管理','操作系统','内存管理',null,5,0],
]
function seed(){
 return {
   folders:[{id:'d1',name:'数据结构',color:0},{id:'d2',name:'考研数学',color:1}],
   courses:lessons.map(([name,subject,slide,type,color,total],i)=>({
    id:'c'+i,name,original:name,subject,slide,type,color,total,
    folder:i>=8&&i<=11?'d1':i>=12&&i<=14?'d2':'',
    state:i===1?'running':i===3||!total?'failed':'done',
    made:i===1?3:i===3?8:total,at:i===0?4:1,when:['刚刚','12 分钟前','昨天','昨天'][i]|| (i-2)+' 天前'
   }))
 }
}
const key='edumind.home.design.45.v1'
function demoLibrary(){
 const data=seed()
 const empty=data.courses.pop()
 empty.when='昨天'
 data.courses.splice(3,0,empty)
 return data
}
let db=demoLibrary()
try{ db=JSON.parse(localStorage.getItem(key))||db }catch{}
// Bring the two cover examples together in the existing prototype as well.
const emptyIndex=db.courses.findIndex(c=>c.id==='c24'&&!c.made&&c.when==='22 天前')
if(emptyIndex>=0){
 const [empty]=db.courses.splice(emptyIndex,1)
 empty.when='昨天'
 db.courses.splice(3,0,empty)
}
let expanded=false,folder='',sort='recent',filter='all',q='',limit=12,drag='',anchor
// Shared samples are independent of edits to the learner's own courses.
const sampleCourses=seed().courses
const publicSamples=[4,6,2,7,5,12].map(i=>sampleCourses[i])
let guest=location.hash==='#guest', shared=guest
function selectLibrary(next){
 if(next==='recent'&&guest){login();return}
 shared=next==='shared'
 folder='';sort='recent';clearFilters()
 sidebar();render()
}
function changeIdentity(asGuest){
 modal.close()
 menu.hidden=true;menu.replaceChildren();drag=''
 guest=asGuest
 expanded=false
 if(guest)goal.value=''
 selectLibrary(guest?'shared':'recent')
 scrollTo(0,0)
 notify(guest?'已切换至访客预览':'已登录示例账号 Lee')
}
function login(){
 dialog('登录后继续','<p>登录后可以查看最近学习、整理课程和生成新课。</p><div class="choices">'+action('login','登录示例账号 Lee','user')+'</div>')
}
function libraryMenu(el){
 const row=(label,symbol,value,chosen,act='scope')=>
  `<button data-act="${act}" data-id="${value}" class="${chosen?'selected':''}">${icon(symbol,17)}${label}${chosen?icon('check',15):''}</button>`
 const views=folder?row('最近学习','clock','recent',sort==='recent','order'):row('最近学习','clock','recent',!shared)+row('共享课程','book','shared',shared)+'<hr>'
 pop(el,views+row('按名称','sort','name',sort==='name','order'))
}
const find=id=>[...db.folders,...db.courses].find(o=>o.id===id)
const isFolder=o=>db.folders.includes(o)
const count=id=>db.courses.filter(c=>!c.deleted&&c.folder===id).length
const controls=[['home','学习首页'],['chart','学习分析'],['pen','错题本']]
const states={all:'全部状态',done:'已完成',running:'生成中',failed:'生成失败'}
const menu=$('#menu'),modal=$('#modal'),search=$('#searchbox input'),grid=$('#grid')
const action=(act,label,symbol,id='',cls='')=>`<button class="${cls}" data-act="${act}" data-id="${id}">${symbol?icon(symbol,17):''}${esc(label)}</button>`
const tool=(act,label,symbol,id='')=>`<button class="icon" title="${esc(label)}" aria-label="${esc(label)}" data-act="${act}" data-id="${id}">${icon(symbol)}</button>`
let timer
function notify(s){
 const o=$('output')
 o.textContent=s;o.classList.add('shown')
 clearTimeout(timer);timer=setTimeout(()=>o.classList.remove('shown'),2600)
}
function save(msg){
 try{localStorage.setItem(key,JSON.stringify(db))}catch{}
 render()
 notify(msg)
}
const slot=$('#slot'), goal=$('#goal')
const promptText='输入学习目标，比如「用生活中的例子讲清楚银行家算法」'
function dockComposer(){
 // The slot stays in the document so docking cannot shift the grid.
 const docked=!folder&&slot.getBoundingClientRect().bottom<=24
 if(document.body.classList.contains('docked')===docked)return
 document.body.classList.toggle('docked',docked)
 goal.placeholder=docked?'想学点什么？输入目标，新建一门课…':promptText
}
function layout(){
 $('#brand').innerHTML='<h1>'+logo+'</h1><p>今天想学点什么？</p>'
 goal.placeholder=promptText
 $('#create').innerHTML='进入课堂'+icon('up',18)
 $('#example').innerHTML=icon('bulb',17)+'<span>试试示例</span>'
 const nav=([k,s])=>`<button class="nav" data-act="${k}" title="${s}" aria-label="${s}">${icon(k,21)}<span>${s}</span></button>`
 $('#rail').innerHTML=`<div class="identity">
   <button id="rail-logo">${logo}${icon('panel',22)}</button>
   ${tool('toggle','收起侧栏','panel')}
 </div>
 <nav>${controls.map(nav).join('')}</nav>
 <div class="spacer"></div>${[['settings','设置']].map(nav).join('')}
 <button class="account" data-act="account" title="Lee · 示例账号"><strong>L</strong><span>Lee</span></button>`
 sidebar();render()
 new ResizeObserver(dockComposer).observe($('#studio'))
}
function sidebar(){
 const account=$('#rail .account')
 account.title=guest?'登录 / 注册':'Lee · 示例账号'
 account.setAttribute('aria-label',account.title)
 account.innerHTML=guest?'<strong>'+icon('user',20)+'</strong><span>登录 / 注册</span>':'<strong>L</strong><span>Lee</span>'
 document.body.classList.toggle('wide',expanded)
 const brand=$('#rail-logo')
 brand.dataset.act=expanded?'home':'toggle'
 brand.setAttribute('aria-label',expanded?'学习首页':'展开侧栏')
 if(expanded)brand.removeAttribute('aria-expanded')
 else brand.setAttribute('aria-expanded','false')
 $('.identity .icon').hidden=!expanded
 $('#rail nav').inert=innerWidth<=760&&!expanded
 $('#rail .nav[data-act="home"]').classList.toggle('active',true)
}
function render(){
 const parent=find(folder),title=parent?.name
 const order=shared?'共享课程':folder?'文件夹内排序':'最近学习'
 const searchBtn=tool('search','搜索','search')
 const addBtn=tool('add','新建文件夹','addfolder')
 const orderBtn=`<button data-act="sort" class="order">${icon(shared?'book':'clock',18)}${order}${sort==='name'?'<small>按名称</small>':''}${icon('down',15)}</button>`
 const filterBtn=filter==='all'?tool('filter','筛选状态','sort'):action('filter',states[filter],'sort')
 document.body.classList.toggle('inside',!!title)
 dockComposer()
 $('#tools').innerHTML=`
 ${title?`<div class="crumb">${tool('home','返回全部课程','back')}<h2>${esc(title)}</h2></div>`:''}
 ${orderBtn}${searchBtn}${shared?'':filterBtn}
 ${!title&&!shared?addBtn:''}`
 limit=12
 draw()
}
function cards(){
 const match=x=>x.name.toLowerCase().includes(q)
 const list=shared?publicSamples.filter(match):db.courses.filter(c=>!c.deleted&&(!folder||c.folder===folder)&&match(c)&&(filter==='all'||c.state===filter))
 const groups=shared||folder||filter!=='all'?[]:db.folders.filter(match)
 if(sort==='name'){
   const compare=(a,b)=>a.name.localeCompare(b.name,'zh-CN')
   list.sort(compare);groups.sort(compare)
 }
 return groups.concat(list)
}
function draw(){
 const list=cards()
 grid.innerHTML=list.slice(0,limit).map(item=>{
  const f=isFolder(item), c=item, n=f?count(item.id):0
  const sub=shared?c.total+' 幕 · '+c.subject:f?n+' 门课程':c.state==='done'?c.total+' 幕 · '+c.when:
   `<span class="${c.state}">${states[c.state]} ${c.total?c.made+'/'+c.total+' 幕':''}</span> · ${c.when}`
  const tag=!f&&c.state==='running'?'<i class="busy"></i>':''
  return `<article class="${f?'folder':'lesson'}" data-key="${item.id}" draggable="${!shared&&!f}">
   <button class="open" data-act="${shared?'public':'open'}" data-id="${item.id}" aria-label="打开${esc(item.name)}">
    <div class="cover">${f?folderArt(item,n):cover(c)}${tag}</div>
    <div class="caption"><h3 title="${esc(item.name)}">${esc(item.name)}</h3><p>${sub}</p></div>
   </button>
   ${shared?'':tool('options',item.name+' 更多','dots',item.id)}
   </article>`
 }).join('')||`<div class="empty">${icon(q?'search':'folder',34)}<p>${q||filter!=='all'?'没有匹配的结果':folder?'在课程的更多菜单里，选择移动到这个文件夹':'还没有课程'}</p>
 ${q||filter!=='all'?action('clear','清除筛选'):folder?action('home','返回全部课程'):''}</div>`
 $('#more').innerHTML=limit<list.length?action('more','加载更多','down'):''
 if(limit<list.length)requestAnimationFrame(loadVisiblePage)
}
function loadVisiblePage(){
 const more=$('#more')
 if(more.firstElementChild&&more.getBoundingClientRect().top<=innerHeight+100){
  limit+=12
  draw()
 }
}
window.addEventListener('scroll',loadVisiblePage,{passive:true})
window.addEventListener('resize',loadVisiblePage)
function pop(el,html){
 if(!menu.hidden&&anchor===el){menu.hidden=true;return}
 anchor=el;menu.dataset.scroll=scrollY;menu.innerHTML=html;menu.hidden=false
 const r=el.getBoundingClientRect()
 const x=Math.max(8,Math.min(innerWidth-menu.offsetWidth-8,r.right-menu.offsetWidth))
 menu.style.left=x+'px'
 menu.style.top=(r.bottom+menu.offsetHeight>innerHeight-10?Math.max(6,r.top-menu.offsetHeight-4):r.bottom+5)+'px'
 menu.querySelector('button')?.focus({preventScroll:true})
}
function dialog(title,html,submit='',handler=null,danger=false){
 modal.innerHTML=`<form><header><h2 id="title">${esc(title)}</h2><button type="button" class="icon" aria-label="关闭" data-act="close">${icon('close')}</button></header>${html}
 ${submit?`<footer><button type="button" data-act="close">取消</button><button class="solid ${danger?'red':''}">${submit}</button></footer>`:''}</form>`
 modal.querySelector('form').onsubmit=e=>{e.preventDefault();if(handler&&handler()!==false)modal.close()}
 if(!modal.open)modal.showModal()
 modal.querySelector('input')?.select()
}
function nameDialog(o){
 const f=!o||isFolder(o)
 const look=f?appearance(o||{color:db.folders.length}):null
 const field=`<input required maxlength="${f?24:64}" aria-label="名称" placeholder="输入${f?'文件夹':'课程'}名称" value="${esc(o?.name||'')}">`
 const editor=f?`<div class="folder-editor">
  <div class="folder-heading"><div id="folder-preview"></div>${field}</div>
  <fieldset><legend>颜色</legend><div class="colors">
   ${Object.entries(swatches).map(([label,color])=>`<button type="button" title="${label}" aria-label="${label}" data-tone="${color}" style="--tone:${color}">${icon('check',16)}</button>`).join('')}
   <label class="picker" title="自定义颜色">${icon('plus',16)}<input type="color" aria-label="自定义颜色" value="${look.tone}"></label>
  </div></fieldset>
  <fieldset><legend>图标</legend>
   <button type="button" class="no-icon" data-symbol="none">不显示图标</button>
   <div class="symbols">${Object.entries(symbols).map(([k,title])=>`<button type="button" title="${title}" aria-label="${title}" data-symbol="${k}">${icon(k,22)}</button>`).join('')}</div>
  </fieldset></div>`:field
 dialog(o?(f?'编辑文件夹':'重命名课程'):'新建文件夹', editor+'<p class="error" role="alert"></p>',o?'保存':'创建',()=>{
  const name=modal.querySelector('input').value.trim()
  if(!name||f&&db.folders.some(x=>x!==o&&x.name===name)){
    modal.querySelector('.error').textContent=name?'该文件夹已存在':'请输入名称';return false
  }
  if(o)Object.assign(o,{name},look)
  else db.folders.unshift({id:'d'+Date.now(),name,...look})
  clearFilters()
  save(o?(f?'文件夹已更新':'名称已更新'):'已创建文件夹')
 })
 if(!f)return
 const custom=modal.querySelector('[type=color]')
 function update(){
  $('#folder-preview').innerHTML=folderArt({id:'preview',...look},o?count(o.id):0)
  for(const el of modal.querySelectorAll('[data-tone],[data-symbol]')){
   el.setAttribute('aria-pressed',el.dataset.tone===look.tone||el.dataset.symbol===look.symbol)
  }
  custom.value=look.tone
  const picker=custom.parentElement
  picker.classList.toggle('chosen',!Object.values(swatches).includes(look.tone))
  picker.style.setProperty('--tone',look.tone)
 }
 custom.oninput=()=>{look.tone=custom.value;update()}
 $('.folder-editor').onclick=e=>{
  const target=e.target.closest('[data-tone],[data-symbol]')
  if(!target)return
  Object.assign(look,target.dataset)
  update()
 }
 update()
}
function move(o,id){
 o.folder=id;modal.close()
 save(id?'已移至「'+find(id).name+'」':'已移出文件夹')
}
function clearFilters(){
 q=search.value='';filter='all';$('#searchbox').hidden=true
}
function enter(id=''){
 shared=guest;folder=id;sort='recent';clearFilters();sidebar();render();scrollTo(0,0)
}
function preview(o){
 const resume=o.state==='failed'
 dialog(o.name,`<div class="preview">${cover(o)}</div>
 <p>${o.state==='done'?o.total+' 幕 · 上次学到第 '+o.at+' 幕':o.made?'已保存 '+o.made+' / '+o.total+' 幕':'暂无已保存的课件'}${o.folder?' · '+esc(find(o.folder).name):''}</p>
 <p>原型预览，仅使用本机示例。</p>
 <div class="choices">${o.made?action('study',o.state==='done'?'继续学习':'学习前 '+o.made+' 幕','book',o.id):''}
 ${resume||o.state==='running'?action('finish',resume?(o.made?'继续生成':'重试生成'):'模拟生成完成','refresh',o.id):''}</div>`)
}
function handle(el){
 const {act,id}=el.dataset, o=find(id)
 if(guest&&['pen','chart','catalog'].includes(act)){login();return}
 if(act!=='sort'&&act!=='filter'&&act!=='options')menu.hidden=true
 switch(act){
 case 'home': enter();break
 case 'toggle': {
   const keys=el.matches(':focus-visible')
   expanded=!expanded;sidebar()
   if(keys)$(expanded?'.identity .icon':'#rail-logo').focus({preventScroll:true})
   break
 }
 case 'open': isFolder(o)?enter(id):preview(o);break
 case 'close':modal.close();break
 case 'clear':clearFilters();render();break
 case 'more':limit+=12;draw();break
 case 'add':nameDialog();break
 case 'rename':nameDialog(o);break
 case 'move':
  dialog('移动到文件夹',`<div class="choices">${db.folders.map(f=>action('to',f.name,f.id===o.folder?'check':'folder',f.id)).join('')}${o.folder?action('to','移出文件夹','back',''):''}${!db.folders.length?action('add','新建文件夹','addfolder'):''}</div>`)
  modal.dataset.source=id;break
 case 'to':move(find(modal.dataset.source),id);break
 case 'remove':
  if(!isFolder(o))return
  dialog('删除文件夹？',`<p>将删除「${esc(o.name)}」文件夹，其中的课程会保留在首页。</p>`,
    '删除文件夹',()=>{
     db.courses.forEach(c=>{if(c.folder===id)c.folder=''})
     db.folders=db.folders.filter(f=>f!==o)
     save('已删除文件夹，课程已保留')
    },true);break
 case 'search':$('#searchbox').hidden=false;search.focus();break
 case 'cancelSearch':$('#searchbox').hidden=true;q=search.value='';draw();break
 case 'sort':libraryMenu(el);break
 case 'scope':selectLibrary(id);break
 case 'order':sort=folder?id:(sort==='name'?'recent':'name');render();break
 case 'filter':pop(el,Object.entries(states).map(([k,s])=>action('state',s,k===filter?'check':'',k)).join(''));break
 case 'state':filter=id;render();break
 case 'options':
  pop(el,isFolder(o)?
    action('rename','编辑文件夹','edit',id)+action('remove','删除文件夹','trash',id,'danger'):
    action('rename','重命名','edit',id)+action('move','移动到文件夹','folder',id))
  break
 case 'examples':
  dialog('试试这些学习目标','<div class="choices">'+examples.map((s,i)=>action('pick',s,'bulb',i)).join('')+'</div>')
  break
 case 'pick':$('#goal').value=examples[id];modal.close();$('#goal').focus();break
 case 'study':
  db.courses=[o,...db.courses.filter(c=>c!==o)];o.when='刚刚'
  modal.close();save('模拟进入第 '+o.at+' 幕 · 最近学习已更新');break
 case 'finish':
  if(o.state==='failed'){
   o.state='running'
   if(!o.made){
    o.type='memory';o.total=8;o.made=1;o.slide='内存如何分配？'
    save('示例第一幕已生成，封面已更新')
   }else save('已模拟恢复生成')
  }
  else{o.state='done';o.made=o.total;save('示例课已完成')}
  preview(o);break
 case 'public':{
  const c=publicSamples.find(course=>course.id===id)
  dialog(c.name,'<div class="preview">'+cover(c)+'</div><p>共享课程 · '+c.total+' 幕 · '+c.subject+'</p><p>示例课件预览</p>')
  break
 }
 case 'catalog':
  dialog('测试课程目录',`<div class="choices">${[4,6,2].map(i=>action('sample',lessons[i][0],'book',i)).join('')}</div>`);break
 case 'sample':
  dialog(lessons[id][0],'<div class="preview">'+cover(seed().courses[id])+'</div><p>示例课件预览</p>');break
 case 'guest':changeIdentity(true);break
 case 'login':changeIdentity(false);break
 case 'settings':
  if(guest){login();break}
  location.href='../settings/index.html';break
 case 'account':
  if(guest){login();break}
  dialog('Lee · 示例账号','<p>仅操作浏览器里的示例数据，不会修改真实课程。</p><div class="choices">'+action('guest','切换为访客预览','user')+action('catalog','测试课程目录','book')+action('reset','重置示例数据','restore')+'</div>');break
 case 'reset':db=demoLibrary();modal.close();enter();notify('示例数据已重置');break
 default:notify(el.title+' · 本次仅预览首页')
 }
}
document.addEventListener('click',e=>{
 const el=e.target.closest('[data-act]')
 if(innerWidth<761&&expanded&&!e.target.closest('#rail')&&!modal.open){
  expanded=false;sidebar();e.preventDefault();return
 }
 const toggling=el?.dataset.act==='toggle'
 if(el)handle(el)
 else menu.hidden=true
 if(e.target===modal)modal.close()
 if(innerWidth<761&&expanded&&!toggling){
   expanded=false;sidebar()
 }
})
document.addEventListener('keydown',e=>{
 if(e.key!=='Escape'||modal.open)return
 if(!menu.hidden){menu.hidden=true;anchor?.focus()}
 else if(!$('#searchbox').hidden)handle($('[data-act="cancelSearch"]'))
 else if(expanded){expanded=false;sidebar();$('#rail-logo').focus({preventScroll:true})}
 else if(folder)enter()
})
window.addEventListener('scroll',()=>{if(Math.abs(scrollY-Number(menu.dataset.scroll))>3)menu.hidden=true})
window.addEventListener('resize',()=>menu.hidden=true)
window.addEventListener('hashchange',()=>{if(location.hash==='#guest')changeIdentity(true)})
window.addEventListener('scroll',dockComposer,{passive:true})
window.addEventListener('resize',dockComposer)
matchMedia('(max-width:760px)').addEventListener('change',()=>{expanded=false;sidebar()})
search.oninput=()=>{q=search.value.trim().toLowerCase();limit=12;draw()}
$('#goal').onkeydown=e=>{
 if(!e.isComposing&&e.key==='Enter'&&!e.shiftKey){e.preventDefault();$('#composer').requestSubmit()}
}
$('#composer').onsubmit=e=>{
 e.preventDefault()
 if(guest){login();return}
 const title=$('#goal').value.trim()
 if(!title){$('#goal').focus();notify('先输入想学的内容，或试试示例');return}
 const c={id:'c'+Date.now(),name:title,original:title,subject:'学习目标',type:null,color:0,total:6,state:'running',made:1,at:1,when:'刚刚',folder}
 db.courses.unshift(c);$('#goal').value='';sort='recent';clearFilters()
 if(shared)enter()
 save('示例课程已加入首页')
 preview(c)
}
grid.ondragstart=e=>{
 const card=e.target.closest('.lesson')
 if(!card||shared){e.preventDefault();return}
 drag=card.dataset.key
 e.dataTransfer.setData('text/plain',drag)
}
grid.ondragover=e=>{
 const target=e.target.closest('.folder')
 if(drag&&target){e.preventDefault();target.classList.add('over')}
}
grid.ondragleave=e=>e.target.closest('.folder')?.classList.remove('over')
grid.ondragend=()=>{drag='';document.querySelectorAll('.over').forEach(c=>c.classList.remove('over'))}
grid.ondrop=e=>{
 const dest=e.target.closest('.folder')
 if(drag&&dest){e.preventDefault();move(find(drag),dest.dataset.key);drag=''}
}
layout()

function compareCovers(){
 if(location.hash!=='#covers'||guest)return
 selectLibrary('recent')
 filter='failed'
 render()
 requestAnimationFrame(()=>$('#tools').scrollIntoView({block:'start'}))
}
window.addEventListener('hashchange',compareCovers)
compareCovers()
