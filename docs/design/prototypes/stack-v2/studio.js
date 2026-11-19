// The playback cursor and the exercise draft belong to the classroom, across views.
const params = new URLSearchParams(location.search);
const tabs = ['demo', 'reading', 'practice'];
const labels = ['演示课堂', '讲解详解', '随堂练习'];
const topics = ['有效元素与栈顶','入栈与出栈的规则','容量与边界','从空栈到两次入栈','出栈之后，再次入栈','为什么是后进先出','本课小结'];
const readings = [...course.paragraphs.map(p => p.text), course.summary];
const keys = ['first_pop','after_push','pop_order','final_top'];
const titles = ['第一次出栈','再次入栈','出栈顺序','最后的栈顶'];
const drafts = keys.map(() => '');
const results = keys.map(() => null);
let step = Math.min(4, Math.max(0, parseInt(params.get('step')) || 0));
let view = tabs.includes(params.get('view')) ? params.get('view') : 'demo';
const related = () => step < 3 ? 3 : 4;
let reading = related(), question = 0, timer = null, full = false;
const esc = s => s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const pad = n => String(n).padStart(2,'0');
const action = (name,label,attrs='') => '<button data-action="'+name+'" '+attrs+'>'+label+'</button>';
function diagram(f) {
  const tiles = Array.from({length:3}, (_,i) => {
    const y = 165-i*53, value = f.values[i], filled = value !== undefined;
    return '<g transform="translate(146 '+y+')"><path d="M0 0l84 -26 84 26 -84 27z" fill="'+(filled?'#97d8ba':'#e0eae2')+'" stroke="#88aa9c"/><path d="M0 0l84 27v17L0 17z" fill="'+(filled?'#498c76':'#d2dfd5')+'" stroke="#88aa9c"/><path d="M84 27l84 -27v17l-84 27z" fill="'+(filled?'#216957':'#c2d4c8')+'" stroke="#88aa9c"/><text x="-18" y="8" text-anchor="end" fill="#567268" font-size="13">['+i+']</text>'+(filled?'<text x="84" y="10" text-anchor="middle" fill="#163f33" font-size="30" font-weight="700">'+value+'</text>':'')+(filled && i===f.values.length-1?'<path d="M169 8h35" stroke="#176650"/><circle cx="169" cy="8" r="3" fill="#176650"/><text x="210" y="13" fill="#176650">栈顶 '+value+'</text>':'')+'</g>';
  }).join('');
  return '<svg viewBox="0 0 500 224" role="img" aria-label="栈底到栈顶 '+JSON.stringify(f.values)+'，出栈值 '+(f.popped??'无')+'">'+tiles+(f.popped!==null?'<g transform="translate(336 26)"><rect width="124" height="65" rx="11" fill="#fff0d8" stroke="#c69959"/><text x="12" y="22" font-size="13" fill="#784d1d">已弹出 · value</text><text x="12" y="52" font-size="26" font-weight="bold">8</text></g>':'')+'</svg>';
}
function listing(source,start,end,active) {
  return '<div class="listing">'+source.split('\n').slice(start-1,end).map((line,i)=>'<div class="line '+(start+i===active?'current':'')+'"><i>'+ (start+i)+'</i>'+esc(line)+'</div>').join('')+'</div>';
}
function demo() {
  const f = course.frames[step];
  return '<div class="layout"><div class="panel"><div class="cap"><h2>栈操作轨迹</h2><small>FRAME　'+pad(step+1)+' / 05</small></div><div class="stage"><small>当前操作</small><h3>'+f.operation+'</h3>'+diagram(f)+'<small class="mono">count = '+f.values.length+'　 /　 CAP = 3</small></div><div class="rail">'+course.frames.map((f,i)=>action('step-'+i,f.operation,i===step?'class="active"':'')).join('')+'</div><div class="controls">'+action('play',timer?'Ⅱ 暂停':'▷ 播放','class="primary"')+action('prev','上一步',step===0?'disabled':'')+action('next','下一步',step===4?'disabled':'')+action('reset','↺ 重置')+'</div></div><aside><div class="panel dark"><div class="cap"><h2>代码对照</h2><small>C　/　L'+f.line+'</small></div>'+listing(course.source,full?1:21,course.source.split('\n').length,f.line)+'</div>'+action('full',full?'收起函数定义':'查看完整 C 代码','class="spaced"')+'<div class="panel note"><small>步骤 '+pad(step+1)+'</small><h3>'+['从空栈开始','3 成为栈顶','8 叠在 3 上方','8 出栈，3 成为栈顶','5 成为新栈顶'][step]+'</h3><p>'+course.step_notes[step].note+'</p>'+action('reading','查看这一步的解释 →','class="linkbtn"')+'</div></aside></div>';
}
function menu(items,current,prefix,title) {
  return '<div class="panel"><div class="cap"><h2>'+title+'</h2><small>'+pad(items.length)+'</small></div><div class="readnav">'+items.map((v,i)=>action(prefix+i,pad(i+1)+'　'+v,i===current?'class="active"':'')).join('')+'</div></div>';
}
function reader() {
  return '<div class="layout"><article class="panel article"><small>阅读块　'+pad(reading+1)+' / 07</small><h2>'+topics[reading]+'</h2><p>'+readings[reading]+'</p><div class="feedback"><strong>演示停在 '+course.frames[step].operation+'</strong><p>'+course.step_notes[step].note+'</p>'+action('demo','返回同一步 →','class="linkbtn"')+'</div></article>'+menu(topics,reading,'read-','本课目录')+'</div>';
}
function practice() {
  const k=keys[question], q=course.questions[k], result=results[question];
  return '<div class="layout"><article class="panel article"><small>随堂练习　'+pad(question+1)+' / 04</small><h2>'+titles[question]+'</h2><p id="stem">'+q.stem+'</p><details><summary>查看参考代码 · 完整 C 程序</summary><div class="dark">'+listing(course.transfer.source,1,100)+'</div></details><label for="answer">你的答案</label><input id="answer" aria-describedby="stem" autocomplete="off" placeholder="'+(Array.isArray(course.transfer.questions[k].private_answer)?'输入 JSON 整数数组':'输入一个整数')+'">'+action('submit','提交答案','class="primary"')+'<div role="status">'+(result===null?'':'<div class="feedback"><strong>'+(result?'回答正确':'再看一次操作顺序')+'</strong><p>'+q.explanation+'</p></div>')+'</div></article><aside>'+menu(titles.map((s,i)=>s+(results[i]===null?'':results[i]?'　✓':'　· 待订正')),question,'q-','练习目录')+'<div class="panel dark spaced"><div class="cap"><h2>本组练习情境</h2><small>C　/　main</small></div>'+listing(course.transfer.source,21,100)+'</div></aside></div>';
}
function render() {
  document.querySelector('#tabs').innerHTML=tabs.map((t,i)=>action(t,labels[i],t===view?'class="active" aria-current="page"':'')).join('');
  document.querySelector('#view').innerHTML=view==='demo'?demo():view==='reading'?reader():practice();
  if(view==='practice') document.querySelector('#answer').value=drafts[question];
}
function stop(){clearInterval(timer);timer=null;}
document.addEventListener('input',e=>{if(e.target.id==='answer'){drafts[question]=e.target.value;results[question]=null;document.querySelector('[role=status]').innerHTML='';document.querySelector('[data-action="q-'+question+'"]').textContent=pad(question+1)+'　'+titles[question];}});
document.addEventListener('click',e=>{
  const a=e.target.closest('[data-action]')?.dataset.action;
  if(!a)return;
  if(a==='play'&&!timer){
    if(step===4)step=0;
    timer=setInterval(()=>{step++;if(step===4)stop();render();},2000);
  }else{
    stop();
    if(tabs.includes(a)){if(a==='reading'&&view==='demo')reading=related();view=a;}
    if(a.startsWith('step-'))step=Number(a.slice(5));
    if(a==='next')step=Math.min(4,step+1);
    if(a==='prev')step=Math.max(0,step-1);
    if(a==='reset')step=0;
    if(a==='full')full=!full;
    if(a.startsWith('read-'))reading=Number(a.slice(5));
    if(a.startsWith('q-'))question=Number(a.slice(2));
    if(a==='submit'){
      const field=document.querySelector('#answer');
      try{
        const answer=JSON.parse(field.value), expected=course.transfer.questions[keys[question]].private_answer;
        if(Array.isArray(expected)? !Array.isArray(answer)||!answer.every(Number.isInteger):!Number.isInteger(answer))throw Error();
        results[question]=JSON.stringify(answer)===JSON.stringify(expected);
      }catch{field.setCustomValidity('请按题目要求输入整数或 JSON 整数数组。');field.reportValidity();field.setCustomValidity('');return;}
    }
  }
  render();
});
render();
