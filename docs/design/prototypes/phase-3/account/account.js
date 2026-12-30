// Standalone preview. Never send or persist credentials.
const $ = s => document.querySelector(s);
const esc = s => s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
Object.assign(paths,{
  person:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-1a6 6 0 0 1 6-5.5h4a6 6 0 0 1 6 5.5v1',
  lock:'M7 10V7a5 5 0 0 1 10 0v3M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2Zm6 4v3',
  eye:'M2 12Q12-4 22 12Q12 28 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  hiddenEye:'M3 3l18 18M9 5q7-2 13 7l-3 4M6 7q-2 2-4 5 6 10 14 6M9 10q-2 6 5 5',
  logout:'M10 4H5v16h5M9 12h12m-5-5 5 5-5 5'
});
const auth=$('#auth'), form=$('form'), menu=$('#menu'), account=$('#account'), password=$('#password');
let registering=false, nameShown='', retained=false, timer;
function tell(s){
  clearTimeout(timer);
  $('output').textContent=s;
  $('output').className='shown';
  timer=setTimeout(()=>$('output').className='',2700);
}
$('#rail-logo').innerHTML=mark()+icon('panel');
$('#fold').innerHTML=icon('panel');
$('#rail-logo').onclick=$('#fold').onclick=()=>{
  const open=document.body.classList.toggle('wide');
  $('#rail-logo').ariaLabel=open?'收起侧栏':'展开侧栏';
  menu.hidden=true;
};
$('nav').innerHTML=[['home','我的学习','home'],['chart','学习分析','learning-analysis'],['pen','错题本','mistakes']].map(([key,label,page])=>
  '<a class="nav '+(key==='home'?'active':'')+'" aria-label="'+label+'" href="../index.html#'+page+'">'+icon(key)+'<span>'+label+'</span></a>').join('');
$('h1').innerHTML=$('#wordmark').innerHTML=logo;
$('#example').insertAdjacentHTML('afterbegin',icon('bulb',17));
$('#create').insertAdjacentHTML('beforeend',icon('up',17));
$('#example').onclick=()=>{$('#goal').value='用一个生活中的例子讲清楚银行家算法';$('#goal').focus()};
$('#create').onclick=()=>nameShown?tell('此处仅演示账号流程，学习目标已保留'):openAuth();
$('#profile').insertAdjacentHTML('afterbegin',icon('person',17));
$('#logout').insertAdjacentHTML('afterbegin',icon('logout',17));
const lessons=[
  ['数据结构','从指针到链表','nodes',2,8],['操作系统','进程与线程','process',0,9],
  ['音乐基础','旋律的构成','music',1,9],['操作系统','银行家算法','matrix',3,10]
];
function home(){
  const title=nameShown||'登录 / 注册';
  $('#user').innerHTML='<strong></strong><span></span>';
  $('#user strong').textContent=nameShown?Array.from(nameShown)[0].toUpperCase():'访';
  $('#user span').textContent=title;
  $('#user').ariaLabel=title; $('#user').title=title;
  $('#who').textContent=nameShown;
  $('#tools').innerHTML=icon(nameShown?'clock':'book',18)+(nameShown?'最近学习':'共享课程');
  $('#grid').innerHTML=lessons.map(([subject,slide,type,color,pages])=>
    '<article><div class="cover">'+cover({subject,slide,type,color,made:true})+'</div><div class="caption"><h3>'+slide+'</h3><p>'+pages+' 幕</p></div></article>').join('');
}
function reveal(button,on){
  const field=document.getElementById(button.getAttribute('aria-controls'));
  field.type=on?'text':'password';
  button.ariaLabel=(on?'隐藏':'显示')+(field===password?'密码':'确认密码');
  button.innerHTML=icon(on?'hiddenEye':'eye',19);
}
document.querySelectorAll('.reveal').forEach(b=>b.onclick=()=>reveal(b,document.getElementById(b.getAttribute('aria-controls')).type==='password'));
document.querySelectorAll('[data-icon]').forEach(s=>s.innerHTML=icon(s.dataset.icon,18));
document.querySelectorAll('.close').forEach(b=>{b.innerHTML=icon('close',19);b.onclick=()=>b.closest('dialog').close()});
document.querySelectorAll('dialog').forEach(d=>d.onclick=e=>{
  const r=d.getBoundingClientRect();
  if(e.target===d&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)) d.close();
});
function error(field,message=''){
  const hint=field.closest('.field').querySelector('small');
  hint.hidden=!message;hint.textContent=message;hint.id=field.id+'Hint';
  field.setAttribute('aria-describedby',hint.id);
  field.setAttribute('aria-invalid',String(Boolean(message)));
}
form.oninput=e=>{if(e.target.closest('.field'))error(e.target)};
function mode(toRegister){
  registering=toRegister;
  $('#loginTab').setAttribute('aria-pressed',String(!registering));
  $('#registerTab').setAttribute('aria-pressed',String(registering));
  auth.classList.toggle('registering',registering);
  $('#confirmRow').hidden=$('#keep').hidden=!registering;
  $('#confirmPassword').disabled=!registering;
  password.value=$('#confirmPassword').value='';
  password.placeholder=registering?'15–128 个字符':'请输入密码';
  $('#submit').textContent=registering?'创建账号':'登录';
  document.querySelectorAll('.field input').forEach(f=>error(f));
  document.querySelectorAll('.reveal').forEach(b=>reveal(b,false));
  auth.scrollTop=0;
}
function openAuth(){
  menu.hidden=true;
  mode(location.hash==='#register');
  auth.showModal();
  if(matchMedia('(pointer:fine)').matches) account.focus({preventScroll:true});
  else auth.focus({preventScroll:true});
}
for(const id of ['login','register']) $('#'+id+'Tab').onclick=()=>{
  if(registering===(id==='register'))return;
  history.replaceState(null,'','#'+id);
  mode(id==='register');
};
auth.onclose=()=>{form.reset();mode(false);history.replaceState(null,'','#home')};
$('#fill').onclick=()=>{
  account.value='Lee';
  password.value='EduMind-example-2026';
  if(registering)$('#confirmPassword').value=password.value;
  document.querySelectorAll('.field input').forEach(f=>error(f));
};
form.onsubmit=e=>{
  e.preventDefault();
  const len=Array.from(password.value).length;
  error(account,account.value.trim()?'':'请输入用户名或邮箱');
  error(password,len<15||len>128?'密码需要 15–128 个字符':'');
  error($('#confirmPassword'),registering&&password.value!==$('#confirmPassword').value?'两次输入的密码不一致':'');
  const invalid=$('input[aria-invalid=true]');
  if(invalid){invalid.focus();return}
  nameShown=account.value.trim();retained=$('#remember').checked;
  const created=registering;
  form.reset();auth.close();home();
  tell(created?'已模拟注册，访客进度将随账号保留':'已模拟登录，可从头像查看个人账号');
};
$('#user').onclick=()=>{
  if(!nameShown)return openAuth();
  menu.hidden=!menu.hidden;
  if(!menu.hidden)$('#profile').focus();
};
$('#profile').onclick=()=>{
  menu.hidden=true;
  $('#user').focus();
  $('dl').innerHTML='<dt>用户名或邮箱</dt><dd></dd><dt>保持登录</dt><dd>'+(retained?'已开启':'未开启')+'</dd>';
  $('dd').textContent=nameShown;
  $('#info').showModal();
};
$('#logout').onclick=()=>{
  menu.hidden=true;nameShown='';retained=false;
  $('#goal').value='';home();$('#user').focus();tell('已退出登录');
};
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&!menu.hidden){menu.hidden=true;$('#user').focus()}
});
document.addEventListener('click',e=>{
  if(!e.target.closest('#menu, #user'))menu.hidden=true;
  if(!e.target.closest('#rail, #menu, dialog')&&matchMedia('(max-width:760px)').matches)document.body.classList.remove('wide');
});
window.addEventListener('hashchange',()=>{
  if(location.hash==='#register'||location.hash==='#login'){
    if(auth.open)mode(location.hash==='#register');else openAuth();
  }else if(auth.open)auth.close();
});
home();
if(location.hash!=='#home'){
  $('#user').focus({preventScroll:true});
  openAuth();
}
