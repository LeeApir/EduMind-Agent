const params = new URLSearchParams(location.search);
const tabs = { classroom: '课堂', reading: '讲解详解', practice: '随堂练习' };
const tabsElement = document.querySelector('#tabs');
const view = document.querySelector('#view');
const initialView = params.get('view');
let tab = Object.hasOwn(tabs, initialView) ? initialView : 'classroom';
let selectedCase = null;
let questionIndex = 0;
const exercises = course.practice.questions;
const attempts = exercises.map(() => ({ draft: '', correct: null }));
const initialScene = Math.max(0, lesson.scenes.findIndex(scene => scene.id === params.get('scene')));
const initialCue = Math.min(lesson.scenes[initialScene].cues.length - 1, Math.max(0, Number.parseInt(params.get('cue'), 10) || 0));
const player = createClassroomPlayer(lesson.scenes, initialScene, initialCue, render);
const chapters = [
  ['knowledge', '一、核心知识'],
  ['case-study', '二、详细案例'],
  ['lesson-summary', '三、小结'],
];
const frameLabels = ['初始区间', '比较 8', '更新 right', '比较 2', '更新 left', '命中并返回'];
const escapeText = value => String(value).replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[char]);

function diagram(index, animate = false) {
  const frame = course.frames[index];
  const { left, right, mid, target, phase, updated_endpoint: endpoint } = frame;
  const range = `[${left},${right}]`;
  const retained = phase === 'narrowed';
  const compared = mid !== null;
  const midState = retained ? 'retained' : phase;
  const relation = { less: '<', greater: '>', equal: '==' }[frame.comparison];
  const previous = index > 0 ? course.frames[index - 1] : frame;
  const discarded = course.values.map((_, slot) => slot).filter(slot =>
    retained && slot >= previous.left && slot <= previous.right && (slot < left || slot > right),
  );
  const discardedLabel = discarded.length > 1 ? `${discarded[0]}–${discarded.at(-1)}` : discarded[0];
  const expression = {
    initial: 'mid 尚未计算',
    compare: compared ? `${course.values[mid]} ${relation} ${target}` : '',
    narrowed: endpoint === 'right' ? `right = mid - 1 = ${right}` : `left = mid + 1 = ${left}`,
    found: `return ${frame.returned}`,
  }[phase];
  const annotation = {
    initial: '初始区间包含两端',
    compare: `正在比较 values[${mid}]`,
    narrowed: `排除下标 ${discardedLabel}，保留本轮 mid = ${mid}`,
    found: `values[${mid}] 等于 ${target}，返回下标 ${frame.returned}`,
  }[phase];
  const endpointTag = (name, label) => `<span class="binary-endpoint ${endpoint === name ? 'updated' : ''}">${label}</span>`;
  return `<div class="binary-array" data-frame="${frame.frame_id}" role="img"
      aria-label="${escapeText(`目标 ${target}，闭区间 ${range}，left = ${left}，right = ${right}。${expression}。${annotation}。`)}">
    <div class="binary-array-header">
      <span class="mono">target = ${target}</span>
      <strong class="binary-range">候选闭区间 <span class="mono">${range}</span></strong>
    </div>
    <div class="binary-grid" aria-hidden="true">
      <div class="binary-mid" style="grid-column: ${(mid ?? 0) + 1}">${compared ? `
        <span class="binary-mid-label ${midState}">mid = ${mid}</span>` : ''}</div>
      ${course.values.map((value, slot) => {
        const outside = slot < left || slot > right;
        const style = outside ? 'excluded' : slot === mid ? midState : '';
        return `<span class="binary-cell ${style} ${animate && discarded.includes(slot) ? 'newly-excluded' : ''}" data-slot="${slot}" style="grid-column: ${slot + 1}">${value}</span>
          <span class="binary-index" style="grid-column: ${slot + 1}">[${slot}]</span>`;
      }).join('')}
      <div class="binary-bracket" style="grid-column: ${left + 1} / ${right + 2}"></div>
      <div class="binary-endpoints" style="grid-column: ${left + 1}">
        ${endpointTag('left', `left = ${left}`)}${left === right ? endpointTag('right', `right = ${right}`) : ''}
      </div>
      ${left === right ? '' : `<div class="binary-endpoints" style="grid-column: ${right + 1}">${endpointTag('right', `right = ${right}`)}</div>`}
    </div>
    <div class="binary-result"><strong class="binary-expression mono">${escapeText(expression)}</strong><span>${annotation}</span></div>
  </div>`;
}

function title(reading = false) {
  const back = selectedCase?.fromPractice ? button('practice', '← 返回练习') : button('classroom', '← 返回课堂');
  return `<header class="view-title ${reading ? 'reading-heading' : ''}">
    <div><small>${reading ? '讲解详解' : '数据结构 / 查找'}</small><h1>二分查找</h1></div>
    ${reading ? back : ''}
  </header>`;
}

function classroom() {
  const scene = player.scene();
  const cue = player.cue();
  return `${title()}
    <div class="class-layout">
      <aside class="rail"><div class="rail-heading">场景目录</div>
        <ol class="rail-list">${lesson.scenes.map((item, index) => `<li>${button(
          'scene-' + index, item.title, active(index === player.sceneIndex),
        )}</li>`).join('')}</ol>
        <div class="goal"><small>学习目标</small><p>${lesson.goal}</p></div>
      </aside>
      <section class="stage-card" aria-labelledby="scene-title">
        <div class="stage-title"><span>在升序数组中查找 5</span><h2 id="scene-title">${scene.title}</h2></div>
        <div class="stage-plot binary-stage" data-scene="${scene.id}" data-cue="${player.cueIndex}">${diagram(cue.frame, player.takeMotion())}</div>
        <div class="teacher">
          <span class="teacher-name"><span class="teacher-icon">${icon('layers')}</span>启智导师</span>
          <p class="speech" aria-live="polite">${escapeText(cue.say)}</p>
        </div>
        ${renderClassroomControls(player, {
          showCode: cue.code,
          finishLabel: player.atSceneEnd() && !player.hasNextScene() ? '进入随堂练习' : '',
        })}
      </section>
    </div>`;
}

const lines = course.source.trimEnd().split('\n');
const practiceLines = course.practice.source.trimEnd().split('\n');
const practiceMain = practiceLines.indexOf('int main(void) {') + 1;
function listing([start, end], highlight, source = lines) {
  return `<div class="listing">${source.slice(start - 1, end).map((text, index) => {
    const line = start + index;
    return `<div class="line ${line === highlight ? 'current' : ''}" data-line="${line}"><span aria-hidden="true">${line}</span><code>${escapeText(text)}</code></div>`;
  }).join('')}</div>`;
}

function readingCase(scene, body) {
  const startFrame = selectedCase?.id === scene.id ? selectedCase.frame : scene.defaultFrame;
  const highlight = selectedCase?.id === scene.id ? course.frames[startFrame].line : null;
  return `<section class="handout-topic" id="explain-${scene.id}" tabindex="-1">
    <h3>${scene.caseTitle}</h3>
    ${body}
    <div class="code-panel"><div class="code-title"><strong>binary_search</strong><small>C · L${scene.codeRange.join('–')}</small></div>
      ${listing(scene.codeRange, highlight)}
    </div>
    <details class="trace-disclosure" data-start-frame="${startFrame}">
      <summary>查看逐帧演示</summary>
    </details>
  </section>`;
}

function reading() {
  const [bounds, exclusion, firstRound, followingRounds, edgeCases] = course.paragraphs.map(item => item.text);
  const [first, second, last] = lesson.scenes;
  const paragraph = text => `<p>${escapeText(text)}</p>`;
  const roundThree = followingRounds.indexOf('第 3 轮');
  return `${title(true)}
    <div class="class-layout">
      <nav class="rail handout-nav" aria-labelledby="handout-nav-title">
        <div id="handout-nav-title" class="rail-heading">讲义目录</div>
        <ul class="rail-list">${chapters.map(([id, label]) => `<li><a href="#${id}">${label}</a></li>`).join('')}</ul>
      </nav>
      <article class="study-card handout">
        <section class="handout-section" id="knowledge" tabindex="-1">
          <h2>${chapters[0][1]}</h2>
          <section class="handout-topic"><h3>1.1 在闭区间里取中点</h3>${paragraph(bounds)}</section>
          <section class="handout-topic"><h3>1.2 用升序关系排除候选</h3>${paragraph(exclusion)}</section>
        </section>
        <section class="handout-section" id="case-study" tabindex="-1">
          <h2>${chapters[1][1]}</h2>
          ${readingCase(first, paragraph(firstRound) + paragraph(first.cues[1].say + first.cues[2].say))}
          ${readingCase(second, paragraph(followingRounds.slice(0, roundThree)) + paragraph(second.cues[1].say))}
          ${readingCase(last, paragraph(followingRounds.slice(roundThree)) + paragraph(last.cues[0].say))}
          <details class="program-disclosure">
            <summary>查看完整 C 程序</summary>
            <div class="code-panel">${listing([1, lines.length])}</div>
          </details>
        </section>
        <section class="handout-section handout-summary" id="lesson-summary" tabindex="-1">
          <h2>${chapters[2][1]}</h2>
          ${paragraph(course.summary)}
          <details class="handout-question" id="explain-missing" tabindex="-1" ${selectedCase?.id === 'missing' ? 'open' : ''}>
            <summary>找不到目标或有重复值时怎么办？</summary>${paragraph(edgeCases)}
            ${selectedCase?.id === 'missing' ? `<div class="code-panel">${listing([15, 17], 16)}</div>` : ''}
          </details>
        </section>
      </article>
    </div>`;
}

function practice() {
  const exercise = exercises[questionIndex];
  const { draft, correct } = attempts[questionIndex];
  const format = Array.isArray(exercise.answer) ? '例如 [1,2]' : '输入一个整数';
  return `<header class="view-title"><div><small>二分查找</small><h1>随堂练习</h1></div></header>
    <div class="study-layout">
      <aside class="rail"><div class="rail-heading">练习目录</div>
        <ol class="rail-list">${exercises.map((item, index) => {
          const result = attempts[index].correct;
          const status = result === null ? '' : result ? ' · 正确' : ' · 待订正';
          return `<li>${button('q-' + index, `<span class="rail-number">0${index + 1}</span><span>${escapeText(item.title)}<span data-result>${status}</span></span>`, active(index === questionIndex))}</li>`;
        }).join('')}</ol>
      </aside>
      <article class="study-card exercise-grid">
        <section>
          <small>第 ${questionIndex + 1} / ${exercises.length} 题</small><h2>${escapeText(exercise.title)}</h2>
          <p class="lead-text" id="stem">${escapeText(exercise.stem)}</p>
          <form id="attempt">
            <label for="answer">你的答案</label>
            <input id="answer" name="answer" aria-describedby="stem answer-error" value="${escapeText(draft)}" placeholder="${format}" autocomplete="off" required>
            <button type="submit" class="primary">提交答案</button>
            <p class="field-error" id="answer-error" role="status"></p>
          </form>
          ${correct === null ? '' : `<div class="feedback" role="status" tabindex="-1">
            <strong>${correct ? '回答正确' : '再对照一次区间和代码'}</strong>
            <p>${escapeText(exercise.explanation)}</p>
            ${correct ? '' : button('review-question', escapeText(exercise.review_label) + ' →')}
          </div>`}
        </section>
        <section class="code-panel" aria-label="变式练习代码">
          <div class="code-title"><strong>变式练习代码</strong><small>C · main</small></div>
          ${listing([practiceMain, practiceLines.length], null, practiceLines)}
          <details><summary>查看函数定义</summary>${listing([1, practiceMain - 2], null, practiceLines)}</details>
        </section>
      </article>
    </div>`;
}

function renderTrace(trace, index) {
  trace.dataset.trace = index;
  const frame = course.frames[index];
  trace.innerHTML = `<div class="trace-controls" aria-label="逐帧演示控制">
      ${button('prev-frame', '上一步', disabled(index === 0))}
      ${frameLabels.map((label, step) => button('frame-' + step, label, active(step === index))).join('')}
      ${button('next-frame', '下一步', disabled(index === course.frames.length - 1))}
      ${button('reset-frame', '重置')}
    </div>
    <div class="stage-plot binary-stage">${diagram(index)}</div>
    <div class="code-panel">${listing([4, 14], frame.line)}</div>
    <p aria-live="polite">${escapeText(course.step_notes[index].note)}</p>`;
}

function render() {
  const focused = document.activeElement;
  tabsElement.innerHTML = Object.entries(tabs).map(([id, label]) => button(id, label, active(id === tab))).join('');
  view.innerHTML = tab === 'classroom' ? classroom() : tab === 'reading' ? reading() : practice();
  if (!focused?.dataset.action) return;
  const root = focused.closest('#tabs') ? tabsElement : view;
  root.querySelector(`[data-action="${focused.dataset.action}"]:not(:disabled)`)?.focus({ preventScroll: true });
}

function jumpTo(id) {
  const section = document.getElementById(id);
  section?.focus({ preventScroll: true });
  section?.scrollIntoView({ block: 'start', behavior: 'instant' });
}

document.addEventListener('toggle', event => {
  const details = event.target;
  if (!(details instanceof HTMLDetailsElement) || !details.open || details.dataset.startFrame === undefined) return;
  if (details.querySelector('[data-trace]')) return;
  const trace = document.createElement('div');
  trace.className = 'trace binary-trace';
  renderTrace(trace, Number(details.dataset.startFrame));
  details.append(trace);
}, true);

document.addEventListener('click', event => {
  const link = event.target.closest('.handout-nav a');
  if (link) {
    event.preventDefault();
    jumpTo(link.hash.slice(1));
    return;
  }

  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  const trace = control.closest('[data-trace]');
  if (trace) {
    const index = Number(trace.dataset.trace);
    const steps = { 'prev-frame': index - 1, 'next-frame': index + 1, 'reset-frame': 0 };
    renderTrace(trace, steps[action] ?? Number(action.slice(6)));
    (trace.querySelector(`[data-action="${action}"]:not(:disabled)`) ?? trace.querySelector('[aria-current=true]'))?.focus({ preventScroll: true });
    return;
  }

  const oldTab = tab;
  const enterPractice = action === 'next-cue' && player.atSceneEnd() && !player.hasNextScene();
  if (enterPractice || Object.hasOwn(tabs, action)) {
    if (action === tab) return;
    player.pause();
    selectedCase = null;
    tab = enterPractice ? 'practice' : action;
  } else if (action === 'class-code') {
    player.pause();
    selectedCase = { id: player.scene().id, frame: player.cue().frame };
    tab = 'reading';
  } else if (action === 'review-question') {
    const id = exercises[questionIndex].review;
    const frame = lesson.scenes.find(scene => scene.id === id)?.defaultFrame;
    selectedCase = { id, frame, fromPractice: true };
    tab = 'reading';
  } else if (action.startsWith('q-')) {
    questionIndex = Number(action.slice(2));
  } else if (action === 'play') {
    player.toggle();
  } else if (action === 'prev-cue' || action === 'next-cue') {
    player.step(action === 'next-cue' ? 1 : -1);
  } else if (action.startsWith('scene-')) {
    player.selectScene(Number(action.slice(6)));
  }

  render();
  if (selectedCase) {
    jumpTo('explain-' + selectedCase.id);
  } else if (oldTab !== tab) {
    window.scrollTo({ top: 0, behavior: 'instant' });
    if (tab === 'classroom') view.querySelector('[data-action=class-code]')?.focus({ preventScroll: true });
    if (tab === 'practice') tabsElement.querySelector('[data-action=practice]').focus({ preventScroll: true });
  }
});

document.addEventListener('input', event => {
  const input = event.target;
  if (input.id !== 'answer') return;
  const record = attempts[questionIndex];
  record.draft = input.value;
  record.correct = null;
  view.querySelector('.feedback')?.remove();
  view.querySelector('#answer-error').textContent = '';
  view.querySelector('[aria-current=true] [data-result]').textContent = '';
  input.removeAttribute('aria-invalid');
});

document.addEventListener('submit', event => {
  if (event.target.id !== 'attempt') return;
  event.preventDefault();
  const input = event.target.elements.answer;
  const expected = exercises[questionIndex].answer;
  const raw = input.value.trim();
  let answer;
  let formatError = '';
  if (Array.isArray(expected)) {
    try { answer = JSON.parse(raw); } catch { answer = null; }
    if (!Array.isArray(answer) || answer.length !== 2 || !answer.every(Number.isSafeInteger)) {
      formatError = '请输入包含两个整数的 JSON 数组，例如 [1,2]。';
    }
  } else {
    answer = Number(raw);
    if (!/^[+-]?\d+$/.test(raw) || !Number.isSafeInteger(answer)) formatError = '请输入一个整数。';
  }
  if (formatError) {
    view.querySelector('#answer-error').textContent = formatError;
    input.setAttribute('aria-invalid', 'true');
    input.focus();
    return;
  }
  attempts[questionIndex] = { draft: input.value, correct: JSON.stringify(answer) === JSON.stringify(expected) };
  render();
  view.querySelector('.feedback').focus({ preventScroll: true });
});

render();
