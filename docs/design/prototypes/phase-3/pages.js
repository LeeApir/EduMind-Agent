import { courses, dimensions, lessonExamples, levels, modes, questions, recommendations, typeNames } from './data.js';
import {
  courseOf, filters, grade, hasAnswer, mistakes, persistenceAvailable, quizResult, records, settings, state,
  tally, topicEvidence, topicName,
} from './model.js';
import {
  action, answerText, controls, courseOptions, dateLabel, escape, explanation, icon, levelBadge, link, masteryRings,
  questionNumber, selectField, status, table, topicOptions, typeOptions,
} from './ui.js';

const heading = (title, sub = '', extra = '') => `<header class="page-heading"><div><h1 tabindex="-1">${title}</h1>${sub ? `<div class="page-lead">${sub}</div>` : ''}</div>${extra}</header>`;
const sectionTitle = (title, caption = '') => `<div class="section-heading"><h2>${title}</h2>${caption ? `<span>${caption}</span>` : ''}</div>`;
const counts = ({ right, wrong, self, blank }) =>
  `<div class="counts"><span class="right">答对 <b>${right}</b> 题</span><span class="wrong">答错 <b>${wrong}</b> 题</span><span class="self">待自评 <b>${self}</b> 题</span>${blank ? `<span>未作答 <b>${blank}</b> 题</span>` : ''}</div>`;
const quizLink = (id = '') => `quiz${id ? '/' + id : ''}`;

export function quizPage(showReview, detail) {
  const results = quizResult();
  const done = results.length > 0;
  if (done && !showReview) {
    const wrong = results.filter(entry => entry.result === 'wrong');
    return `${heading('课后练习')}
      <section class="panel recap">${sectionTitle('基础知识测验', '已完成')}${counts(tally(results))}
      <div class="actions">${link('查看解析', 'quiz', 'primary')}${link('课程学习分析 ' + icon('right',16), 'analysis', 'secondary')}</div></section>
      ${wrong.length ? `<section class="panel">${sectionTitle('回顾错题')}${wrong.map(({item}) =>
        `<div class="list-row"><span class="mono">${questionNumber(item)}</span><div><strong>${topicName('banker',item.topics[0])}</strong><p>${item.title}</p></div>
        ${link('查看原题 ' + icon('right',16),quizLink(item.id))}</div>`).join('')}</section>` : ''}`;
  }
  const completed = questions.filter(item => hasAnswer(state.draft[item.id])).length;
  const data = done ? results : questions.map(item => ({ item, value:state.draft[item.id] }));
  return `${heading('基础知识测验', done ? counts(tally(results)) : '共 8 道题', done
    ? link('课程学习分析 ' + icon('right',16),'analysis','secondary')
    : `<span class="save-status" id="save-status">${icon('check',15)} ${completed && persistenceAvailable ? '已自动保存' : '作答自动保存'}</span>`)}
    <div class="quiz-grid"><div class="panel question-sheet">${data.map(({ item,value,result }) => `
      <article class="quiz-question" id="${item.id}" tabindex="-1">
        <div class="question-meta"><span class="number">${questionNumber(item)}</span><span class="type">${typeNames[item.type]}</span>
        ${done ? action('AI 讲解','ai',item.id,'text-action ai-action') : ''}</div>
        <h2>${item.title}</h2>${table(item.table)}
        ${controls(item,value,!done,item.id)}
        ${done ? `<div class="result-controls"><details class="result-detail" ${result === 'wrong' || result === 'self' || detail === item.id ? 'open' : ''}>
          <summary aria-label="第 ${questionNumber(item)} 题解析"><span class="disclosure-marker" aria-hidden="true"></span>${status(result)}</summary>
          ${explanation(item)}
          ${result === 'self' && !state.visitor ? action(state.saved[item.id] ? '取消收藏' : '收藏到错题本','save-essay',item.id,'text-action essay-action') : ''}
        </details>${result === 'wrong' && !state.visitor ? action('再练一题','similar',item.id,'secondary small similar-action') : ''}</div>` : ''}
      </article>`).join('')}</div>
      <aside class="panel answer-card" aria-label="答题卡">
        ${sectionTitle('答题卡', '8 题')}
        <div class="answer-grid">${data.map(({item,value,result},index) => `<button type="button" class="card-cell ${result ?? (hasAnswer(value) ? 'filled' : '')}" data-action="jump" data-value="${item.id}" aria-label="第 ${index+1} 题${done ? '，'+({right:'正确',wrong:'错误',self:'待自评',blank:'未作答'}[result]) : ''}">${index+1}${done ? `<small>${{right:'✓',wrong:'✗',self:'·',blank:'–'}[result]}</small>` : ''}</button>`).join('')}</div>
        ${done ? `<div class="card-footer">${link('返回练习复盘','practice')}${link('打开错题本 ' + icon('right',16),'mistakes')}</div>`
          : `<div class="progress-caption"><span>作答进度</span><strong id="quiz-count">${completed} / 8</strong></div><progress id="quiz-progress" value="${completed}" max="8"></progress>
          ${action('提交','request-submit','','primary block')}
          ${action('填入示例作答','sample','','text-action sample-action')}`}
      </aside>
    </div>`;
}
function chart(distribution) {
  const total = distribution.reduce((sum,value) => sum+value,0);
  return `<div class="mastery-chart"><div class="chart-bars">${distribution.map((number,index) => {
    const [label,color] = levels[index];
    return `<div class="bar-row"><div class="bar-track" aria-hidden="true"><span style="--width:${number/total*100}%;--bar:${color}"></span></div><span>${label}</span><strong>${number} 个</strong></div>`;
  }).join('')}</div>
  ${masteryRings(distribution,"本课知识点")}</div>`;
}

export function analysisPage(course = 'banker') {
  const topics = Object.entries(courses[course].topics).map(([id,[name]]) => ({ id, name, ...topicEvidence(course,id) }));
  const distribution = levels.map((_,i) => topics.filter(topic => topic.level === i).length);
  const results = course==='banker' ? quizResult() : records().filter(entry => courseOf(entry.item)===course);
  const wrong = results.find(entry => entry.result === 'wrong');
  const stats = tally(results);
  const byType = Object.entries(typeNames).map(([key,name]) => [name,tally(results.filter(entry => entry.item.type === key))]);
  return `${heading('课程学习分析','掌握情况与作答依据')}
  <section class="panel mastery-panel">${sectionTitle('知识点掌握情况')}${chart(distribution)}</section>
  ${course==='banker' ? `<section class="panel advice"><div class="accent-icon">${icon('spark',20)}</div><div><h2>AI 学习建议</h2>
    ${wrong ? `<p>第 ${questionNumber(wrong.item)} 题中，你的回答是「${answerText(wrong.item,wrong.value)}」。${wrong.item.explanation}</p>
      ${link('查看第 ' + questionNumber(wrong.item) + ' 题 ' + icon('right',15), quizLink(wrong.item.id))}`
      : results.length && stats.right ? `<p>本次测验已答对 ${stats.right} 道客观题。可以查看各知识点的作答依据，补充尚待评估的内容。</p>${link('查看测验解析','quiz')}`
      : `<p>完成基础测验后，可根据本课的作答结果查看复习建议。</p>${link('前往课后练习','practice')}`}
    </div></section>` : ''}
  <section class="panel knowledge">${sectionTitle('知识点明细')}
    <div class="table-wrap"><table><thead><tr><th>知识点</th><th>掌握状态</th><th>独立作答</th><th>操作</th></tr></thead>
    <tbody>${topics.map(({id,name,level,independent}) => `<tr><th scope="row">${name}</th><td>${levelBadge(level)}</td><td>${independent.length} 道</td><td>${link('查看详情 ' + icon('right',15), (course==='banker'?'analysis/':'analysis/'+course+'/')+id)}</td></tr>`).join('')}</tbody></table></div>
  </section>
  ${course==='banker' ? `<div class="panel analysis-details">
    <details><summary><span class="disclosure-marker" aria-hidden="true"></span>题型表现</summary><div class="detail-body">${results.length
      ? byType.map(([name,scores])=>`<div class="detail-row"><strong>${name}</strong>${counts(scores)}</div>`).join('')
      : '<p>完成测验后可查看各题型的作答情况。</p>'}</div></details>
    <details><summary><span class="disclosure-marker" aria-hidden="true"></span>测验记录</summary><div class="detail-body">${state.quiz
      ? `<div class="detail-row"><div><strong>基础知识测验</strong><p>${dateLabel(state.quiz.at)}</p></div>${link('查看解析','quiz')}</div>`
      : '<p>暂无测验记录。</p>'}</div></details>
  </div>
  ${sectionTitle('拓展学习')}
  <div class="recommendations">${recommendations.map((item,index) => `<article class="panel recommendation"><span class="muted">${item.status}</span><h3>${item.title}</h3><p>${item.reason}</p>${action('了解课程','recommend',index,'secondary small')}</article>`).join('')}</div>` : ''}`;
}

export function knowledgeDetail(topic, course = 'banker') {
  const [,goal,scene] = courses[course].topics[topic];
  const evidence = topicEvidence(course,topic);
  const path = (course==='banker'?'':course+'/') + topic;
  const assisted = evidence.relevant.filter(entry => ['similar','redo'].includes(entry.kind));
  const hinted = evidence.relevant.filter(entry => entry.hinted);
  const subjective = evidence.relevant.filter(entry => entry.result === 'self');
  const recordRow = (entry) => `<div class="detail-row"><span>${entry.kind === 'quiz'
    ? '基础测验 · 第 ' + questionNumber(entry.item) + ' 题' : escape(entry.item.title)}</span>${status(entry.result)}
    ${entry.kind === 'quiz' ? link('查看原题 ' + icon('right',14),quizLink(entry.item.id))
      : action('查看解析','attempt',entry.id,'text-action')}</div>`;
  return `<div class="drawer-content"><div class="drawer-status">${levelBadge(evidence.level)}</div>
    <section><h3>学习目标</h3><p>${goal}</p></section>
    <section><h3>判断依据</h3><p>首次独立作答 ${evidence.independent.length} 道，答对 ${evidence.right} 道。</p>
      ${evidence.level===4 ? '<p>当前独立作答证据不足，可补做同一知识点的练习。</p>' : ''}
      ${evidence.wrong ? `<p>有 ${evidence.wrong} 道独立作答中出现错误，结合下方原题核对判断步骤。</p>` : ''}</section>
    <section><h3>相关作答</h3><div class="evidence-label">首次独立作答</div>${evidence.independent.length ? [...evidence.independent].reverse().map(recordRow).join('') : '<p>暂无记录</p>'}
      <div class="evidence-label">提示后作答</div>${hinted.length ? [...hinted].reverse().map(recordRow).join('') : '<p>暂无记录</p>'}
      <div class="evidence-label">复盘后重做或加练</div>${assisted.length ? [...assisted].reverse().map(recordRow).join('') : '<p>暂无记录</p>'}
      ${subjective.length ? `<div class="evidence-label">待自评</div>${subjective.map(recordRow).join('')}` : ''}</section>
    <section><h3>复习入口</h3><p>${scene}</p><div class="actions">${link('回看课堂','classroom/'+path,'secondary')}${link('阅读讲义','handout/'+path,'secondary')}${action('专项练习','specialize',course+'/'+topic,'primary')}</div></section></div>`;
}

export function bookTabs(personalized) {
  return `<div class="book-heading">${heading('错题本')}<nav aria-label="错题本页面" class="book-tabs">${[
    ['mistakes','全部错题'],['personalized','个性化练习'],
  ].map(([route,label]) => `<a href="#${route}" ${personalized === (route==='personalized') ? 'aria-current="page"' : ''}>${label}</a>`).join('')}</nav></div>`;
}

const kindNames = { quiz:'基础测验', redo:'重新作答', similar:'相似题', smart:'智能推荐', weak:'薄弱点强化', challenge:'进阶挑战', custom:'自定义练习' };
export function historyList(entries) {
  return entries.map(entry => `<div class="history-entry"><div class="detail-row"><strong>${kindNames[entry.kind]}</strong><span>${dateLabel(entry.at)}</span>${status(entry.result)}</div>
    <p>作答：${answerText(entry.item,entry.value)}</p><p>${entry.item.type==='essay'?'参考答案':'正确答案'}：${answerText(entry.item,entry.item.answer)}</p><p>${entry.item.explanation}</p></div>`).join('');
}
export function bookPage(openItems, closedCourses, redo, histories) {
  const all = mistakes();
  const visible = all.filter(({item,mastered}) => (!filters.course || courseOf(item)===filters.course)
    && (!filters.topic || item.topics.includes(filters.topic)) && (!filters.type || item.type===filters.type)
    && (!filters.difficulty || String(item.attrs[0])===filters.difficulty)
    && (filters.mastery === '' || mastered === (filters.mastery==='done')));
  const courseGroups = Object.entries(courses).filter(([id]) => visible.some(({item}) => courseOf(item)===id));
  const filterTopics = filters.course ? topicOptions(filters.course) : [['','全部知识点'], ...courseOptions.flatMap(([id])=>topicOptions(id).slice(1))];
  return `${bookTabs(false)}
    <div class="panel filters">${selectField('课程','course',[['','全部课程'],...courseOptions],filters.course,'filter')}
    ${selectField('知识点','topic',filterTopics,filters.topic,'filter')}
    ${selectField('题型','type',typeOptions,filters.type,'filter')}
    ${selectField('难度','difficulty',[['','全部难度'],...dimensions[0].slice(1).map((label,i)=>[String(i+1),label])],filters.difficulty,'filter')}
    ${selectField('巩固状态','mastery',[['','全部状态'],['pending','待巩固'],['done','已巩固']],filters.mastery,'filter')}</div>
    ${courseGroups.length ? courseGroups.map(([id,course]) => {
      const entries = visible.filter(({item}) => courseOf(item)===id);
      return `<details class="panel course-group" data-course-group="${id}" ${closedCourses.has(id) ? '' : 'open'}>
      <summary><span class="disclosure-marker" aria-hidden="true"></span><strong>${course.name}</strong><span class="group-count">${entries.length} 题</span></summary>
      <div>${entries.map(({item,history,wrong,mastered}) => {
        const latest = history[0];
        return `<details class="mistake" data-mistake="${item.id}" ${openItems.has(item.id) ? 'open' : ''}>
          <summary><span class="disclosure-marker" aria-hidden="true"></span><span><strong>${item.title}</strong><small>${typeNames[item.type]} · ${topicName(id,item.topics[0])}</small></span><span class="group-count">${mastered ? '已巩固' : wrong ? '答错 '+wrong+' 次' : '已收藏'}</span></summary>
          <div class="mistake-body">${redo === item.id ? `<form data-form="redo" data-id="${item.id}">${table(item.table)}${controls(item,undefined,true,'redo-answer')}
            <div class="actions"><button class="primary" type="submit">提交</button>${action('返回复盘','cancel-redo',item.id,'text-action')}</div><p class="form-feedback" role="status"></p></form>`
            : `<div class="own-answer"><small>上次作答 · ${kindNames[latest.kind]}</small><p>${answerText(item,latest.value)} ${status(latest.result)}</p></div>
              ${table(item.table)}${explanation(item,true)}
              <div class="actions">${item.type === 'essay'
                ? action(state.selfReviews[item.id] ? '更新自评' : '自评','self',item.id)
                : action('重新作答','redo',item.id,'primary')}
                ${wrong ? action('再练一题','similar',item.id) : ''}
                ${action(histories.has(item.id)?'收起历次记录':'历次记录','histories',item.id,'text-action')}
                ${id==='banker' ? link('回看讲解','classroom/'+item.topics[0]) : ''}
                ${action(mastered?'移回待巩固':'标记已巩固','master',item.id,'text-action')}
              </div>
              ${state.selfReviews[item.id] ? `<p class="muted">自评：${escape(state.selfReviews[item.id])}</p>` : ''}
              ${histories.has(item.id) ? `<div class="histories"><h3>历次记录</h3>${historyList(history)}</div>` : ''}`}
          </div></details>`;
      }).join('')}</div></details>`;
    }).join('') : `<section class="panel empty"><div class="accent-icon">${icon('bookmark',22)}</div>
      <h2>${all.length ? '没有符合筛选条件的错题' : '错题本还是空的'}</h2><p>${all.length ? '可以切换课程或查看全部巩固状态。' : '基础测验与练习中的错题会自动收录在这里。'}</p>
      ${all.length ? action('清除筛选','clear-filter') : link('前往课后练习','practice','primary')}</section>`}`;
}
export function practiceFields(scope) {
  return `${selectField('课程','course',courseOptions,settings.course,scope)}
    ${selectField('相关知识点（选填）','topic',topicOptions(settings.course),settings.topic,scope)}`;
}
export function personalizedPage() {
  const recent = records().filter(entry => ['smart','weak','challenge','custom'].includes(entry.kind)).reverse().slice(0,5);
  return `${bookTabs(true)}
    <section class="panel practice-select">${practiceFields('practice')}</section>
    <div class="practice-modes">${modes.map(([id,name,description,symbol]) => `<button type="button" class="panel mode" data-action="mode" data-value="${id}">
      <span class="accent-icon">${icon(symbol,22)}</span><span><strong>${name}</strong><small>${description}</small></span>${icon('right',17)}</button>`).join('')}</div>
    <section class="panel recent">${sectionTitle('最近练习')}${recent.length ? recent.map(entry => `<div class="list-row"><div><strong>${topicName(courseOf(entry.item),entry.item.topics[0])}</strong><p>${courses[courseOf(entry.item)].name} · ${kindNames[entry.kind]}</p></div>${status(entry.result)}${action('查看解析','attempt',entry.id,'text-action')}</div>`).join('') : '<p>完成一道个性化练习后，可在这里回看解析。</p>'}</section>`;
}
export function customization() {
  return `<div class="practice-select dialog-fields">${practiceFields('custom')}</div>
  <form data-form="custom"><div class="axis-list">${dimensions.map(([label,...values],index) => `<fieldset><legend>${label}</legend>
    <div class="segment">${values.map((name,i)=>`<label><input type="radio" name="axis-${index}" value="${i+1}" ${settings.attrs[index]===i+1?'checked':''}><span>${name}</span></label>`).join('')}</div></fieldset>`).join('')}</div>
  <p class="muted">从固定题库选一道最接近设置的题，反馈中显示实际四维。</p>
  <div class="actions end">${action('取消','close')}${'<button class="primary" type="submit">生成一道题</button>'}</div></form>`;
}
export function lessonPage(page, topic, back, course = 'banker') {
  const topics = courses[course].topics;
  const key = Object.hasOwn(topics,topic) ? topic : course==='banker' ? 'request' : Object.keys(topics)[0];
  const data = topics[key];
  const path = (course==='banker'?'':course+'/') + key;
  const [example,principle,steps] = lessonExamples[key];
  const reading = page==='handout';
  return `${heading(reading ? '课程讲义' : '课堂',data[2], back ? link('返回刚才的位置',back,'secondary') : '')}
    <section class="panel lesson"><h2>${data[0]}</h2><p>${data[1]}</p>
    <h3>${reading ? '一、核心知识' : example}</h3><p>${principle}</p>
    ${key==='safety' ? table(questions[4].table) : ''}
    <h3>${reading ? '二、详细案例' : '例题推演'}</h3><p>${steps}</p>
    <div class="actions">${course==='banker' ? link('前往课后练习','practice','primary') : ''}${link('查看知识点详情','analysis/'+path,'secondary')}</div></section>`;
}
export function coursePage(page) {
  return `${heading(page==='home'?'我的学习':'我的课程')}
    <article class="panel course-preview"><div class="accent-icon">${icon('book',24)}</div><div><span class="muted">操作系统</span><h2>银行家算法</h2><p>学习安全状态、资源请求与安全序列判断。</p><div class="actions">${link('课后练习','practice','primary')}${link('课堂','classroom','secondary')}${link('学习分析','analysis','secondary')}</div></div></article>`;
}
