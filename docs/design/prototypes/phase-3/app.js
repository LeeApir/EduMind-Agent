import { courses, modes, questions, recommendations, typeNames } from './data.js';
import {
  addAttempt, choosePractice, courseOf, filters, grade, hasAnswer, persistenceAvailable, question,
  records, reset, save, seedAnswers, settings, state, submitQuiz, switchVisitor, topicName,
} from './model.js';
import {
  analysisPage, bookPage, coursePage, customization, historyList, knowledgeDetail, lessonPage,
  personalizedPage, quizPage,
} from './pages.js';
import { action, answerText, controls, escape, explanation, icon, link, questionNumber, status, table } from './ui.js';
import { courseAnalysisRoute, learningFilters, loadAnalysisSample, noteLesson, resetLearningFilters } from './learning-data.js';
import { learningPage } from './learning-pages.js';

const shell = document.querySelector('#workspace');
const overlay = document.querySelector('#overlay');
const openItems = new Set();
const closedCourses = new Set();
const histories = new Set();
let redo = '';
let activity;
let previousFocus;
let mobileOpen = false;
let renderedPage;
let renderedCourse;
let returnTo = '';
let detailOrigin = '';
let overlayReturn = '';
let preparation = 'ready';
let preparationTimer;

const courseTabs = [['classroom','课堂'],['handout','课程讲义'],['practice','课后练习'],['analysis','学习分析']];
const pageNames = { home:'我的学习', courses:'我的课程', practice:'课后练习', quiz:'课后练习', classroom:'课堂', handout:'课程讲义', analysis:'课程学习分析', 'learning-analysis':'学习分析', mistakes:'错题本', personalized:'个性化练习' };
const privatePages = new Set(['courses','mistakes','personalized','analysis','learning-analysis']);
const current = () => {
  const [page, first, second] = location.hash.slice(1).split('/');
  const hasCourse = ['analysis','classroom','handout'].includes(page) && Object.hasOwn(courses,first);
  return { page:Object.hasOwn(pageNames,page) ? page : 'practice', detail:hasCourse ? second : first, course:hasCourse ? first : 'banker' };
};
function announce(message) { document.querySelector('#announcement').textContent = message; }
function go(route) {
  if (location.hash === '#' + route) render();
  else location.hash = route;
}
function navItem(page, name, symbol, isCurrent) {
  return `<a class="nav-item" href="#${page}" ${isCurrent ? 'aria-current="page"' : ''} aria-label="${name}" title="${name}">${icon(symbol)}<span>${name}</span></a>`;
}
function frame(page, content, course) {
  const activeCourse = !['home','courses','mistakes','personalized','learning-analysis'].includes(page);
  const tabs = courseTabs.filter(([route])=>course==='banker'||route!=='practice').map(([route,label]) =>
    `<a href="#${route}${course==='banker'?'':'/'+course}" ${page===route || (page==='quiz' && route==='practice') ? 'aria-current="page"' : ''}>${label}</a>`).join('');
  return `<a class="skip-link" href="#main" data-action="skip">跳到主要内容</a>
    <aside class="sidebar ${mobileOpen?'mobile-open':''}" id="sidebar">
      <header class="sidebar-header"><a href="#home" class="brand" aria-label="启智学伴 我的学习"><span class="brand-mark">启</span><span class="brand-text">启智学伴<small>EduMind</small></span></a>
      <button type="button" class="sidebar-toggle" aria-controls="sidebar" aria-expanded="${!state.collapsed}" aria-label="${state.collapsed?'展开侧栏':'收起侧栏'}" data-action="collapse">${state.collapsed?'<span class="brand-mark">启</span>':''}${icon('menu',19)}</button></header>
      <nav class="sidebar-links" aria-label="主导航"><p>我的学习空间</p>
        ${navItem('home','我的学习','home',page==='home')}
        ${navItem('courses','我的课程','book',page==='courses'||(activeCourse&&page!=='analysis'))}
        ${navItem('mistakes','错题本','bookmark',['mistakes','personalized'].includes(page))}
        ${navItem('learning-analysis','学习分析','chart',page==='learning-analysis')}
      </nav>
      <div class="sidebar-bottom"><button type="button" class="nav-item" title="设置" aria-label="设置" data-action="settings">${icon('sliders')}<span>设置</span></button>
        <button type="button" class="nav-item identity" data-action="identity" aria-label="${state.visitor?'登录 / 注册':'本地学习身份'}"><span class="avatar">${state.visitor?'访':'L'}</span><span>${state.visitor?'登录 / 注册':'本地学习身份'}</span></button>
      </div>
    </aside>
    <div class="workspace-body"><header class="topbar"><button type="button" class="mobile-toggle icon-button" data-action="mobile" aria-label="导航" aria-controls="sidebar" aria-expanded="${mobileOpen}">${icon('menu')}</button>
        <div class="breadcrumbs"><span>学习空间</span>${icon('right',13)}<strong>${pageNames[page]}</strong></div><span class="prototype-label">交互原型</span>
    </header>
    ${activeCourse ? `<div class="course-bar"><div class="course-bar-inner">
      <a class="course-return" href="#courses" aria-label="返回我的课程">${icon('arrow',18)}</a>
      <div class="course-label"><span>${courses[course].subject}</span><strong>${courses[course].name}</strong></div>
      <nav class="course-tabs" aria-label="课程导航">${tabs}</nav>
    </div></div>`:''}
    <main class="main" id="main" tabindex="-1">${content}</main></div>`;
}
function hideOverlay() {
  overlay.dataset.kind = '';
  if (overlay.open) overlay.close();
}
function showOverlay(title, content, kind = 'modal') {
  if (!overlay.open) previousFocus = document.activeElement;
  overlay.dataset.kind = kind;
  overlay.className = kind === 'drawer' ? 'drawer' : '';
  overlay.innerHTML = `<div class="overlay-header"><h2 id="overlay-title">${title}</h2><button class="icon-button" type="button" aria-label="关闭" data-action="close">${icon('close',21)}</button></div><div class="overlay-body">${content}</div>`;
  if (!overlay.open) overlay.showModal();
}
function render() {
  if (state.visitor && privatePages.has(current().page)) {
    history.replaceState(null,'','#practice');
    render(); showLogin(); return;
  }
  const { page,detail,course } = current();
  const samePage = page === renderedPage;
  const scroll = window.scrollY;
  const pageChanged = !samePage;
  if (pageChanged) {
    hideOverlay();
    mobileOpen = false;
  }
  shell.classList.toggle('collapsed',state.collapsed);
  if (!samePage || page !== 'analysis' || !detail || renderedCourse!==course) {
    let content;
    if (page==='practice' || page==='quiz') {
      if (preparation==='ready' || state.quiz) content = quizPage(page==='quiz',detail);
      else content = `<header class="page-heading"><h1 tabindex="-1">课后练习</h1></header>
        <section class="panel empty" aria-live="polite"><div class="accent-icon">${icon('clip',22)}</div>
        <h2>${preparation==='loading'?'正在准备基础知识测验':'基础知识测验准备失败'}</h2>
        <p>${preparation==='loading'?'试题就绪后可直接作答。':'可以单独重试准备题目。'}</p>
        ${preparation==='failed'?action('重试','prepare-quiz','','primary'):''}</section>`;
      if (page==='quiz' && returnTo) content = `<div class="return-row">${link(icon('arrow',16)+(returnTo.startsWith('learning-analysis')?' 返回学习分析':' 返回知识点详情'),returnTo)}</div>` + content;
    } else if (page==='analysis') content = analysisPage(course);
    else if (page==='learning-analysis') content = learningPage(detail);
    else if (page==='mistakes') content = bookPage(openItems,closedCourses,redo,histories);
    else if (page==='personalized') content = personalizedPage();
    else if (page==='classroom' || page==='handout') content = lessonPage(page,detail,detailOrigin,course);
    else content = coursePage(page);
    shell.innerHTML = frame(page,content,course);
  }
  renderedPage = page;
  renderedCourse = course;
  const trendScroll = shell.querySelector('.trend-scroll');
  if (trendScroll) trendScroll.scrollLeft = trendScroll.scrollWidth;
  if (page==='analysis' && detail && Object.hasOwn(courses[course].topics,detail)) {
    showOverlay(topicName(course,detail),knowledgeDetail(detail,course),'drawer');
  }
  if (page==='quiz' && detail) jump(detail);
  else if (pageChanged) {
    document.querySelector('main h1')?.focus({preventScroll:true});
    window.scrollTo(0,0);
  } else window.scrollTo(0,scroll);
}
function jump(id) {
  const element = document.getElementById(id);
  element?.focus({preventScroll:true});
  element?.scrollIntoView({ block:'start', behavior:'instant' });
}
function repaintInPlace() {
  const { page } = current();
  const scroll = window.scrollY;
  const main = document.querySelector('main');
  if (page==='mistakes') main.innerHTML = bookPage(openItems,closedCourses,redo,histories);
  else if (page==='personalized') main.innerHTML = personalizedPage();
  else render();
  window.scrollTo(0,scroll);
}
function changeIdentity(visitor) {
  switchVisitor(visitor);
  resetLearningFilters();
  clearTimeout(preparationTimer); preparation='ready';
  openItems.clear(); closedCourses.clear(); histories.clear(); redo=''; returnTo=''; detailOrigin=''; activity=null;
  hideOverlay();
  go('practice');
}
function refreshDraft(item) {
  const filled = hasAnswer(state.draft[item.id]);
  shell.querySelector(`[data-action="jump"][data-value="${item.id}"]`)?.classList.toggle('filled',filled);
  const completed = questions.filter(entry => hasAnswer(state.draft[entry.id])).length;
  document.querySelector('#quiz-count').textContent = completed+' / 8';
  document.querySelector('#quiz-progress').value = completed;
  document.querySelector('#save-status').innerHTML = persistenceAvailable
    ? icon('check',15)+' 已自动保存' : '作答保存在当前页面';
}
function inputValue(form, name) {
  const data = new FormData(form).getAll(name);
  return data.length > 1 ? data : data[0];
}
function startPractice(mode, original) {
  if (state.visitor) return showLogin();
  activity = { mode, original, item:choosePractice(mode,original) };
  questionOverlay();
}
function questionOverlay() {
  const { mode, original, item, entry } = activity;
  const name = original
    ? (original.id.startsWith('q') ? '第 '+questionNumber(original)+' 题 · 相似题' : '错题巩固 · 相似题')
    : modes.find(([id]) => id===mode)[1];
  showOverlay(name,`<div class="exercise-dialog"><div class="muted">${courses[courseOf(item)].name} · ${topicName(courseOf(item),item.topics[0])} · ${typeNames[item.type]}</div>
    <h3>${item.title}</h3>${table(item.table)}
    ${entry ? `${controls(item,entry.value,false,'exercise-answer')}<div class="feedback"><strong>${status(entry.result)}</strong>${explanation(item)}</div>
    <div class="actions end">${action(original && current().page==='quiz' && original.id.startsWith('q') ? '返回第 '+questionNumber(original)+' 题' : original ? '返回原题' : '返回个性化练习','close','','primary')}</div>`
    : `<form data-form="exercise">${controls(item,undefined,true,'exercise-answer')}<p class="form-feedback" role="status"></p>
      <div class="actions end">${action('取消','close')}<button type="submit" class="primary">提交</button></div></form>`}</div>`,'exercise');
}
function showLogin(ai = false) {
  showOverlay(ai?'登录后使用 AI 讲解':'登录后继续',`<p>此原型使用模拟身份。切换后可继续当前演示。</p>
    <div class="actions end">${action('取消','close')}${action('使用本地学习身份','login','','primary')}</div>`,'login');
}
function showSettings() {
  showOverlay('原型设置', `<p>作答及复盘记录保存在当前浏览器的演示数据中。</p>
    <div class="setting-row"><div><strong>演示身份</strong><p>${state.visitor?'共享课访客':'本地学习身份'}</p></div>${action(state.visitor?'切换本地学习身份':'切换访客预览','toggle-visitor')}</div>
    ${state.quiz ? '' : `<div class="setting-row"><div><strong>测验准备状态</strong><p>体验单独重试题目的流程。</p></div>${action('演示准备失败','prepare-failure')}</div>`}
    <div class="setting-row"><div><strong>重新体验</strong><p>清除本原型中的测验和练习记录。</p></div>${action('重置演示数据','confirm-reset')}</div>`);
}
function showAI(item) {
  if (state.visitor) return showLogin(true);
  const actual = state.quiz?.answers[item.id];
  const result = grade(item,actual);
  const feedback = result==='wrong' ? '对照你的回答与正确判断，沿下列步骤再推演一次。' : result==='self'
    ? '可以用参考答案的关键点对照自己的表达。' : result==='right'
    ? '你的选择与参考答案一致。试着用下列依据解释这一步。' : '可以先尝试作答，再与参考答案对照。';
  showOverlay('AI 讲解',`<span class="level demo-level">固定示例</span><h3>${item.title}</h3>
    <p><strong>你的回答：</strong>${answerText(item,actual)}</p><p>${feedback}</p>${explanation(item)}
    <div class="actions end">${action('返回原题','close','','primary')}</div>`);
}

function handleAction(event) {
  const button = event.target.closest('[data-action]');
  if (!button) return;
  event.preventDefault();
  const { action:name, value } = button.dataset;
  const { page, detail, course } = current();
  switch (name) {
    case 'skip': document.querySelector('main').focus(); break;
    case 'collapse': {
      state.collapsed = !state.collapsed; save();
      shell.classList.toggle('collapsed',state.collapsed);
      button.setAttribute('aria-expanded',String(!state.collapsed));
      button.setAttribute('aria-label',state.collapsed?'展开侧栏':'收起侧栏');
      button.innerHTML = (state.collapsed?'<span class="brand-mark">启</span>':'') + icon('menu',19);
      break;
    }
    case 'mobile': {
      mobileOpen = !mobileOpen;
      shell.querySelector('.sidebar').classList.toggle('mobile-open',mobileOpen);
      button.setAttribute('aria-expanded',String(mobileOpen));
      if (mobileOpen) shell.querySelector('.sidebar-links a')?.focus();
      else button.focus();
      break;
    }
    case 'jump': jump(value); break;
    case 'sample': seedAnswers(); render(); announce('已填入示例作答，可修改后提交。'); break;
    case 'prepare-failure': hideOverlay(); preparation='failed'; go('practice'); break;
    case 'prepare-quiz':
      preparation='loading'; render();
      preparationTimer = setTimeout(() => {
        preparation='ready';
        if (['practice','quiz'].includes(current().page)) render();
      },700);
      break;
    case 'request-submit':
      if (questions.every(item => hasAnswer(state.draft[item.id]))) { submitQuiz(); go('quiz'); }
      else showOverlay('提交基础测验',`<p>还有 ${questions.filter(item => !hasAnswer(state.draft[item.id])).length} 道题未完成。提交后可查看解析。</p>
        <div class="actions end">${action('继续作答','close')}${action('提交','finish-quiz','','primary')}</div>`);
      break;
    case 'finish-quiz': hideOverlay(); submitQuiz(); go('quiz'); break;
    case 'ai': showAI(question(value)); break;
    case 'similar': startPractice('similar',question(value)); break;
    case 'mode':
      if (state.visitor) showLogin();
      else if (value==='custom') showOverlay('自定义练习',customization(),'custom');
      else startPractice(value);
      break;
    case 'settings': showSettings(); break;
    case 'identity': if (state.visitor) showLogin(); else showSettings(); break;
    case 'toggle-visitor': changeIdentity(!state.visitor); break;
    case 'login': changeIdentity(false); break;
    case 'confirm-reset': showOverlay('重置演示数据',`<p>清除本原型保存的作答和练习记录？</p><div class="actions end">${action('取消','close')}${action('确认重置','reset','','primary')}</div>`); break;
    case 'reset':
      clearTimeout(preparationTimer); preparation='ready';
      reset(); resetLearningFilters(); openItems.clear(); closedCourses.clear(); histories.clear(); redo=''; returnTo=''; detailOrigin=''; activity=null; hideOverlay(); go('practice');
      break;
    case 'analysis-sample': loadAnalysisSample(); render(); announce('已加载演示记录'); break;
    case 'save-essay':
      state.saved[value] = !state.saved[value]; save();
      button.textContent = state.saved[value] ? '取消收藏' : '收藏到错题本';
      announce(state.saved[value] ? '已收藏到错题本' : '已取消收藏');
      break;
    case 'redo': redo=value; openItems.add(value); repaintInPlace(); shell.querySelector('[name="redo-answer"]')?.focus({preventScroll:true}); break;
    case 'cancel-redo': redo=''; repaintInPlace(); break;
    case 'histories':
      if (histories.has(value)) histories.delete(value); else histories.add(value);
      repaintInPlace(); shell.querySelector(`[data-action="histories"][data-value="${value}"]`)?.focus({preventScroll:true});
      break;
    case 'master': state.mastered[value] = !state.mastered[value]; save(); repaintInPlace(); announce(state.mastered[value] ? '已标记为巩固' : '已移回待巩固'); break;
    case 'self': showOverlay('记录自评',`<form data-form="self" data-id="${value}"><label class="field"><span>对照参考答案写下备注</span><textarea name="self-note" maxlength="400" rows="4" required>${escape(state.selfReviews[value])}</textarea></label><div class="actions end">${action('取消','close')}<button type="submit" class="primary">保存自评</button></div></form>`); break;
    case 'attempt': {
      const entry = records().find(record => record.id===value);
      if (overlay.dataset.kind==='drawer') overlayReturn = courseAnalysisRoute(course,detail);
      if (entry) showOverlay('练习解析',`<h3>${entry.item.title}</h3>${table(entry.item.table)}${historyList([entry])}${explanation(entry.item)}`);
      break;
    }
    case 'specialize': [settings.course,settings.topic] = value.split('/'); go('personalized'); break;
    case 'clear-filter': Object.assign(filters,{ course:'',topic:'',type:'',difficulty:'',mastery:'' }); repaintInPlace(); break;
    case 'recommend': {
      const rec = recommendations[Number(value)];
      showOverlay(rec.title,`<p>${rec.reason}</p><p class="muted">${rec.status}${rec.position?' · '+rec.position:''}</p>
      <div class="actions end">${action('取消','close')}${action(rec.button,'recommend-open',value,'primary')}</div>`);
      break;
    }
    case 'recommend-open': {
      const rec = recommendations[Number(value)];
      showOverlay(rec.title,`<p>${rec.preview}</p>${rec.status==='新主题'?'<p class="muted">已生成固定大纲示例。</p>':''}<div class="actions end">${action('返回学习分析','close','','primary')}</div>`);
      break;
    }
    case 'close': overlay.close(); break;
  }
}
function pickerMenu(trigger) {
  return document.getElementById(trigger.getAttribute('aria-controls'));
}
function highlightOption(trigger, option) {
  const menu = pickerMenu(trigger);
  menu.querySelector('[data-active]')?.removeAttribute('data-active');
  option.setAttribute('data-active','');
  trigger.setAttribute('aria-activedescendant',option.id);
}
function setPickerMenu(trigger, open) {
  const menu = pickerMenu(trigger);
  menu.hidden = !open;
  trigger.setAttribute('aria-expanded',String(open));
  if (open) highlightOption(trigger,menu.querySelector('[aria-selected="true"]'));
  else trigger.removeAttribute('aria-activedescendant');
}
function selectOption(trigger, option) {
  const { picker:scope,key } = trigger.dataset;
  const target = scope==='learning' ? learningFilters : scope==='filter' ? filters : settings;
  const value = option.dataset.pickerChoice;
  setPickerMenu(trigger,false);
  if (value !== target[key]) {
    target[key] = value;
    if (key==='course' && scope!=='learning') target.topic = '';
    if (scope==='custom') showOverlay('自定义练习',customization(),'custom'); else repaintInPlace();
  }
  document.getElementById(trigger.id)?.focus({preventScroll:true});
}

document.addEventListener('click',handleAction);
document.addEventListener('click',event => {
  const field = event.target.closest('.select-field');
  const trigger = field?.querySelector('[data-picker]');
  const open = document.querySelector('[data-picker][aria-expanded="true"]');
  if (open && open !== trigger) setPickerMenu(open,false);
  if (!trigger) return;
  const option = event.target.closest('[data-picker-choice]');
  if (option) selectOption(trigger,option);
  else if (trigger.contains(event.target)) setPickerMenu(trigger,trigger !== open);
});
document.addEventListener('pointerdown',event => {
  if (event.target.closest('[data-picker-choice]')) event.preventDefault();
});
document.addEventListener('pointerover',event => {
  const option = event.target.closest('[data-picker-choice]');
  if (option) highlightOption(option.closest('.select-field').querySelector('[data-picker]'),option);
});
function showTrendDay(event) {
  const day = event.target.closest('[data-trend]');
  if (!day) return;
  document.getElementById('trend-detail').textContent = day.dataset.trend;
  document.getElementById('trend-tooltip').textContent = day.dataset.trend;
}
document.addEventListener('pointerover',showTrendDay);
document.addEventListener('focusin',showTrendDay);
document.addEventListener('click',showTrendDay);
document.addEventListener('focusout',event => {
  if (event.target.matches('[data-picker][aria-expanded="true"]')) {
    setPickerMenu(event.target,false);
  }
});
document.addEventListener('keydown',event => {
  const trigger = event.target;
  if (!trigger.matches('[data-picker]')) return;
  const open = trigger.getAttribute('aria-expanded') === 'true';
  if (!open && !['ArrowDown','ArrowUp'].includes(event.key)) return;
  if (!['ArrowDown','ArrowUp','Home','End','Enter',' ','Escape'].includes(event.key)) return;
  event.preventDefault();
  if (!open) { setPickerMenu(trigger,true); return; }
  const options = Array.from(pickerMenu(trigger).querySelectorAll('[role="option"]'));
  const active = options.findIndex(option => option.hasAttribute('data-active'));
  let next;
  switch (event.key) {
    case 'Escape': event.stopPropagation(); setPickerMenu(trigger,false); return;
    case 'Enter':
    case ' ': selectOption(trigger,options[active]); return;
    case 'Home': next=options[0]; break;
    case 'End': next=options.at(-1); break;
    case 'ArrowUp': next=options[Math.max(0,active-1)]; break;
    case 'ArrowDown': next=options[Math.min(options.length-1,active+1)]; break;
  }
  highlightOption(trigger,next);
  next.scrollIntoView({block:'nearest'});
});
document.addEventListener('click',event => {
  const anchor = event.target.closest('a[href^="#"]');
  if (!anchor || anchor.dataset.action) return;
  const target = anchor.hash.slice(1);
  const { page,detail,course } = current();
  if (page==='analysis' && detail && (target.startsWith('classroom/') || target.startsWith('handout/'))) detailOrigin = courseAnalysisRoute(course,detail);
  else if (page==='learning-analysis' && detail==='history' && /^(classroom|handout)(\/|$)/.test(target)) detailOrigin = 'learning-analysis/history';
  else if (!/^(classroom|handout)(\/|$)/.test(target)) detailOrigin = '';
  if (page==='analysis' && detail && target.startsWith('quiz/')) returnTo = courseAnalysisRoute(course,detail);
  else if (page==='learning-analysis' && target.startsWith('quiz')) returnTo = 'learning-analysis/'+(detail || 'overview');
  else if (target.startsWith('quiz')) returnTo = '';
  if (state.visitor && privatePages.has(target.split('/')[0])) {
    event.preventDefault(); showLogin(); return;
  }
  if (target === location.hash.slice(1) && mobileOpen) {
    mobileOpen=false; shell.querySelector('.sidebar')?.classList.remove('mobile-open');
    shell.querySelector('.mobile-toggle')?.setAttribute('aria-expanded','false');
  }
});
document.addEventListener('input', event => {
  const field = event.target;
  if (field.name?.startsWith('axis-') && field.checked) settings.attrs[Number(field.name.slice(5))] = Number(field.value);
  const article = field.closest('.quiz-question');
  if (!article || state.quiz) return;
  const item = question(article.id);
  state.draft[item.id] = item.type==='multiple'
    ? [...article.querySelectorAll('input:checked')].map(input => input.value) : field.value;
  article.querySelectorAll('.option').forEach(label => label.classList.toggle('selected',label.querySelector('input').checked));
  save(); refreshDraft(item);
});
document.addEventListener('toggle', event => {
  const element = event.target;
  if (element.dataset.mistake) {
    if (element.open) openItems.add(element.dataset.mistake); else openItems.delete(element.dataset.mistake);
  }
  if (element.dataset.courseGroup) {
    if (element.open) closedCourses.delete(element.dataset.courseGroup); else closedCourses.add(element.dataset.courseGroup);
  }
},true);
document.addEventListener('submit', event => {
  const form = event.target;
  const kind = form.dataset.form;
  if (!kind) return;
  event.preventDefault();
  if (kind==='custom') { startPractice('custom'); return; }
  if (kind==='self') {
    state.selfReviews[form.dataset.id] = String(inputValue(form,'self-note')).trim();
    save(); hideOverlay(); repaintInPlace(); announce('已保存自评'); return;
  }
  const item = kind==='redo' ? question(form.dataset.id) : activity.item;
  const input = inputValue(form,kind==='redo'?'redo-answer':'exercise-answer');
  if (!hasAnswer(input)) { form.querySelector('.form-feedback').textContent='请先作答。'; return; }
  const value = item.type==='multiple' ? [input].flat() : input;
  if (kind==='redo') {
    addAttempt(item,value,'redo'); redo=''; openItems.add(item.id); repaintInPlace(); announce('已保存重做结果'); return;
  }
  activity.entry = addAttempt(item,value,activity.mode,activity.original?.id);
  questionOverlay();
});
overlay.addEventListener('close', () => {
  const kind = overlay.dataset.kind;
  if (!kind || overlay.open) return;
  overlay.dataset.kind = '';
  if (kind==='drawer') {
    const { course,detail } = current();
    history.replaceState(null,'','#'+courseAnalysisRoute(course));
    shell.querySelector(`a[href="#${courseAnalysisRoute(course,detail)}"]`)?.focus({preventScroll:true});
  } else if (overlayReturn) {
    const route = overlayReturn; overlayReturn='';
    if (location.hash === '#'+route) render(); else go(route);
  } else {
    if (previousFocus?.isConnected) previousFocus.focus({preventScroll:true});
    if (kind==='exercise' && ['mistakes','personalized'].includes(current().page)) repaintInPlace();
  }
});
function enterRoute() {
  const { page,course,detail } = current();
  if (page==='mistakes' && Object.hasOwn(courses,detail)) {
    Object.assign(filters,{ course:detail,topic:'',type:'',difficulty:'',mastery:'' });
  }
  if (page==='personalized' && Object.hasOwn(courses,detail)) {
    if (settings.course!==detail) Object.assign(settings,{ course:detail,topic:'' });
  }
  if (page==='classroom' || page==='handout') noteLesson(page,course,detail);
  hideOverlay();
  render();
}
window.addEventListener('hashchange',enterRoute);
window.addEventListener('keydown', event => {
  if (event.key==='Escape' && mobileOpen && !overlay.open) shell.querySelector('.mobile-toggle')?.click();
});
enterRoute();
