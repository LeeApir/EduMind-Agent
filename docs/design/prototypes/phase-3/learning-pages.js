import { courses, levels } from './data.js';
import {
  activityTypes, courseAnalysisRoute, dayLabel, historyGroups, learningFilters, lessonRoute, localDay, overviewData, profileData, timeRanges,
} from './learning-data.js';
import { state, tally, topicName } from './model.js';
import { action, answerText, courseOptions, escape, icon, link, masteryRings, questionNumber, selectField, status } from './ui.js';

const tabs = [['overview','学习概览'],['profile','学习画像'],['history','学习记录']];
const hour = new Intl.DateTimeFormat('zh-CN',{ hour:'2-digit',minute:'2-digit',hourCycle:'h23' });
const shortDay = day => day.slice(5).replace('-','/');
const allCourses = [['','全部课程'],...courseOptions];
const section = title => `<div class="section-heading"><h2>${title}</h2></div>`;
const proofLink = (label,entry) => entry.kind==='quiz'
  ? link(label,'quiz/'+entry.item.id) : action(label,'attempt',entry.id,'text-action');
const proofLabel = entry => entry.kind==='quiz' ? '第 '+questionNumber(entry.item)+' 题' : '查看作答';
const filtersFor = tab => {
  if (tab==='overview') return selectField('时间范围','range',timeRanges,learningFilters.range,'learning');
  if (tab==='profile') return selectField('课程','profileCourse',courseOptions,learningFilters.profileCourse,'learning');
  return '';
};

export function learningPage(tab) {
  const active = tabs.some(([id])=>id===tab) ? tab : 'overview';
  return `<div class="learning-dashboard"><header class="page-heading"><h1 tabindex="-1">学习分析</h1>
    ${!state.analysisSampleLoaded ? action('加载演示记录','analysis-sample','','secondary small') : ''}</header>
    <div class="learning-toolbar"><nav class="book-tabs" aria-label="学习分析页面">${tabs.map(([id,label])=>
      `<a href="#learning-analysis/${id}" ${active===id?'aria-current="page"':''}>${label}</a>`).join('')}</nav>${filtersFor(active)}</div>
    ${active==='profile'?profilePage():active==='history'?historyPage():overviewPage()}
  </div>`;
}
function metrics(values) {
  return `<dl class="panel learning-metrics">${values.map(([label,value,unit])=>
    `<div><dt>${label}</dt><dd><strong>${value}</strong><span>${unit}</span></dd></div>`).join('')}</dl>`;
}
function trend(bars) {
  const maximum = Math.max(4,...bars.map(bar=>Math.ceil(bar.total/4)*4));
  const ticks = [maximum,maximum*0.75,maximum*0.5,maximum*0.25,0];
  const newest = bars.findLast(bar=>bar.total) ?? bars.at(-1);
  return `<section class="panel trend-panel">${section('学习趋势 · 每日练习量')}
    <div class="trend-detail-wrap">
      <p id="trend-detail" class="trend-detail" tabindex="0">${escape(trendLabel(newest))}</p>
      <p id="trend-tooltip" class="trend-tooltip" aria-hidden="true">${escape(trendLabel(newest))}</p>
    </div>
    <div class="trend-layout"><div class="trend-scale" aria-hidden="true">${ticks.map(tick=>`<span>${tick}</span>`).join('')}</div>
    <div class="trend-scroll"><div class="trend-bars" style="--days:${bars.length}">
      ${bars.map(bar=>`<button type="button" class="trend-day" data-trend="${escape(trendLabel(bar))}" aria-label="${escape(trendLabel(bar))}">
        <span class="trend-bar" style="--height:${bar.total/maximum*100}%"></span>
        <span class="trend-date" aria-hidden="true">${shortDay(bar.day)}</span></button>`).join('')}
    </div></div></div></section>`;
}
function trendLabel({day,total,counts}) {
  const entries = Object.entries(counts).filter(([,count])=>count);
  return `${shortDay(day)} · ${total ? entries.map(([course,count])=>courses[course].name+' '+count+' 道').join('、') : '无练习'}`;
}
function overviewPage() {
  const { bars,courseRows,days,activeCourses,completed,reviewed } = overviewData();
  const distribution = levels.map((_,index)=>courseRows.reduce((sum,course)=>sum+course.distribution[index],0));
  return `${metrics([['学习天数',days,'天'],['参与课程',activeCourses,'门'],['完成练习',completed,'道'],['复习错题',reviewed,'道']])}
  <div class="overview-charts">${trend(bars)}
    <section class="panel overview-mastery">${section('当前掌握情况')}
      <div class="overview-rings">${masteryRings(distribution,'知识点总数')}
        <ul class="mastery-legend">${levels.map(([label,color],index)=>`<li><i style="--dot:${color}"></i><span>${label}</span><strong>${distribution[index]}</strong></li>`).join('')}</ul>
      </div></section></div>
  <section class="panel overview-courses">${section('课程学习情况')}
    <div class="table-wrap"><table><thead><tr><th scope="col">课程名称</th><th scope="col">当前知识点掌握分布</th><th scope="col">完成练习</th><th scope="col">最近学习</th><th scope="col"><span class="sr-only">课程分析</span></th></tr></thead><tbody>
    ${courseRows.map(({course,name,distribution,total,practices,latest})=>{
      const summary = distribution.map((count,index)=>levels[index][0]+' '+count+' 个').join('，');
      const href = courseAnalysisRoute(course);
      return `<tr><th scope="row"><a href="#${href}" class="overview-course-link" aria-label="查看${name}课程分析">${name}</a></th>
        <td><div class="mastery-strip" role="img" aria-label="${summary}" title="${summary}">
          ${distribution.map((count,index)=>count ? `<span style="--width:${count/total*100}%;--segment:${levels[index][1]}"></span>` : '').join('')}</div></td>
        <td>${practices} 道</td><td>${latest?dayLabel(localDay(latest)):'暂无记录'}</td>
        <td class="overview-course-arrow">${icon('right',17)}</td></tr>`;
    }).join('')}</tbody></table></div>
  </section>`;
}
function radar(axes) {
  const positions = axes.map((_,index)=>{
    const angle = index*Math.PI/3-Math.PI/2;
    return [Math.cos(angle),Math.sin(angle)];
  });
  const point = (index,radius) => [220+positions[index][0]*radius,138+positions[index][1]*radius].map(Math.round).join(',');
  const complete = axes.every(axis=>axis.score!==null);
  const assessed = axes.map((axis,index)=>axis.score===null?null:point(index,axis.score*92));
  const accessible = axes.map(axis=>axis.name+' '+(axis.score===null?'待评估':`独立答对 ${axis.right}/${axis.proof.length}`)).join('，');
  return `<svg class="profile-radar" viewBox="0 0 440 286" role="img" aria-label="${accessible}">
    ${[23,46,69,92].map(radius=>`<polygon class="radar-grid" points="${axes.map((_,i)=>point(i,radius)).join(' ')}"/>`).join('')}
    ${axes.map((axis,i)=>{
      const [x,y] = point(i,110).split(',');
      const anchor = i===0||i===3?'middle':i<3?'start':'end';
      return `<line class="radar-grid" x1="220" y1="138" x2="${point(i,92).split(',')[0]}" y2="${point(i,92).split(',')[1]}"/>
        <text x="${x}" y="${Number(y)+5}" text-anchor="${anchor}">${axis.name}${axis.score===null?`<tspan x="${x}" dy="19" class="radar-muted">待评估</tspan>`:''}</text>`;
    }).join('')}
    ${complete ? `<polygon class="radar-fill" points="${assessed.join(' ')}"/>` : assessed.map((position,i)=>{
      const next = assessed[(i+1)%axes.length];
      if (!position || !next) return '';
      const [x1,y1] = position.split(',');
      const [x2,y2] = next.split(',');
      return `<line class="radar-line" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;
    }).join('')}
    ${assessed.filter(Boolean).map(position=>{ const [cx,cy]=position.split(','); return `<circle class="radar-dot" cx="${cx}" cy="${cy}" r="4"/>`; }).join('')}
  </svg>`;
}
function assessment(data,course) {
  const { latestRight,latestWrong }=data;
  if (!data.axes.some(axis=>axis.score!==null)) return '<p class="muted">待评估。积累更多有效作答后，这里会显示本课评价。</p>';
  return `<p>本课已完成 ${data.independent.length} 道可核验的首次独立作答，可对照原题查看表现。</p>
    ${latestRight ? `<div class="assessment-note"><h3>表现较好</h3><p>最近一次独立答对的是「${topicName(course,latestRight.item.topics[0])}」相关题目。</p>${proofLink(proofLabel(latestRight),latestRight)}</div>` : ''}
    ${latestWrong ? `<div class="assessment-note"><h3>建议加强</h3><p>这道题中你答的是「${answerText(latestWrong.item,latestWrong.value)}」。${latestWrong.item.explanation}</p>${proofLink(proofLabel(latestWrong),latestWrong)}</div>` : ''}
    ${link('查看错题 '+icon('right',15),'mistakes/'+course)}`;
}
function evidence(data) {
  const reviewRows = entries => entries.length ? entries.map(entry=>`<div class="evidence-record"><span>${entry.item.title}</span>${status(entry.result)}${proofLink('查看作答',entry)}</div>`).join('') : '<p class="muted">暂无记录。</p>';
  return `<details class="profile-proof"><summary><span class="disclosure-marker" aria-hidden="true"></span>查看分析依据</summary>
    ${data.axes.map(axis=>`<details><summary><span class="disclosure-marker" aria-hidden="true"></span><strong>${axis.name}</strong>
      <span class="evidence-dots" aria-hidden="true">${axis.proof.map(entry=>entry.result==='right'?'●':'○').join(' ')}</span>
      <span class="muted">${axis.proof.length?`独立答对 ${axis.right}/${axis.proof.length}`:'暂无独立作答'}</span></summary>
      ${axis.proof.length?axis.proof.map(entry=>`<div class="evidence-record"><span>${entry.item.title}</span>${status(entry.result)}${proofLink(proofLabel(entry),entry)}</div>`).join(''):'<p class="muted">待评估</p>'}
      </details>`).join('')}
    <div class="proof-reviews"><h3>提示后作答</h3>${reviewRows(data.hinted)}</div>
    <div class="proof-reviews"><h3>错题复盘</h3>${reviewRows(data.reviews)}</div>
  </details>`;
}
function profilePage() {
  const course = learningFilters.profileCourse;
  const data = profileData(course);
  return `${metrics([['首次独立作答',data.independent.length,'道'],['使用提示',data.hinted.length,'次'],['重做错题',data.reviews.filter(entry=>entry.kind==='redo').length,'道'],['涉及知识点',data.topics,'个']])}
  <div class="profile-columns">
    <section class="panel profile-ability">${section('能力表现')}
      ${data.axes.some(axis=>axis.score!==null)?radar(data.axes):
        `<div class="profile-empty"><h3>待评估</h3><p>积累有效作答后，可以查看能力表现和分析依据。</p>${link(course==='banker'?'前往课后练习':'开始本课练习',course==='banker'?'practice':'personalized/'+course,'secondary small')}</div>`}
      ${data.attempts.length?evidence(data):''}
    </section>
    <section class="panel profile-assessment"><div class="section-heading"><h2>${icon('spark',19)} AI 学习评价</h2><span>固定反馈</span></div>${assessment(data,course)}</section>
  </div>`;
}
function historyEvent(event) {
  const {type,course,topic,entry,quiz,at} = event;
  let detail, destination;
  if (quiz) {
    const { right,wrong,self,blank }=tally(quiz);
    detail = `答对 ${right} 题、答错 ${wrong} 题、待自评 ${self} 题${blank?', 未答 '+blank+' 题':''}`;
    destination = link('查看解析','quiz');
  } else if (entry) {
    detail = topicName(course,entry.item.topics[0])+' · '+({ right:'正确',wrong:'错误',self:'待自评' }[entry.result] ?? '已作答');
    destination = proofLink(type==='review'?'查看记录':'查看解析',entry);
  } else {
    detail = courses[course].topics[topic][2];
    destination = link(type==='classroom'?'继续学习':'继续阅读',lessonRoute(type,course,topic));
  }
  return `<li class="timeline-event"><time datetime="${at}">${hour.format(new Date(at))}</time>
    <div><strong>${activityTypes[type]}</strong><p>${courses[course].name} · ${detail}</p></div>${destination}</li>`;
}
function historyPage() {
  const groups = historyGroups();
  return `<div class="panel history-pickers">
    ${selectField('课程','course',allCourses,learningFilters.course,'learning')}
    ${selectField('活动类型','type',[['','全部活动'],...Object.entries(activityTypes)],learningFilters.type,'learning')}
    ${selectField('时间范围','historyRange',timeRanges,learningFilters.historyRange,'learning')}
  </div>
  <section class="panel timeline-panel" aria-label="学习活动时间线">${groups.size
    ? Array.from(groups,([day,events])=>`<section><h2><time datetime="${day}">${dayLabel(day)}</time></h2><ul class="timeline-events">${events.map(historyEvent).join('')}</ul></section>`).join('')
    : '<div class="profile-empty"><h2>没有符合条件的学习记录</h2><p>试试更换筛选条件，或从课后练习开始。</p></div>'}</section>`;
}
