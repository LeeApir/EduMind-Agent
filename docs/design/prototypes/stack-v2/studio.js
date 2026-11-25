const params = new URLSearchParams(location.search);
const tabs = { classroom: '课堂', reading: '讲解详解', practice: '随堂练习' };
const keys = ['first_pop', 'after_push', 'pop_order', 'final_top'];
const titles = ['第一次出栈', '再次入栈', '出栈顺序', '最后的栈顶'];
const submissions = keys.map(() => ({ draft: '', submitted: false }));
const sceneParam = params.get('scene');
const sceneAliases = { 'predict-pop': 'pop', 'predict-push': 'push' };
const initialScene = lesson.scenes.findIndex(item => item.id === (sceneAliases[sceneParam] ?? sceneParam));
let sceneIndex = Math.max(0, initialScene);
let cueIndex = Math.min(
  lesson.scenes[sceneIndex].cues.length - 1,
  Math.max(0, Number.parseInt(params.get('cue'), 10) || 0),
);
let tab = Object.hasOwn(tabs, params.get('view')) ? params.get('view') : 'classroom';
const initialTopic = explanationTopics.find(item => item.id === params.get('topic'));
let highlightedCase = initialTopic?.id;
const traceFrames = new Map();
const traceAvailable = Boolean(course.frames?.length && course.step_notes?.length === course.frames.length);
if (traceAvailable && initialTopic?.frame !== undefined && params.has('step')) {
  const requestedFrame = Number.parseInt(params.get('step'), 10) || 0;
  traceFrames.set(initialTopic.id, Math.min(course.frames.length - 1, Math.max(0, requestedFrame)));
}
let question = 0;
let timer = null;
let deadline = 0;
let remaining = null;
let hasStarted = false;
let animateCue = false;

const tabsElement = document.querySelector('#tabs');
const view = document.querySelector('#view');
const scene = () => lesson.scenes[sceneIndex];
const cue = () => scene().cues[cueIndex];
const atSceneEnd = () => cueIndex === scene().cues.length - 1;
const hasNextScene = () => sceneIndex + 1 < lesson.scenes.length;
const escapeText = value => String(value).replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[char]);
const button = (action, label, attrs = '') => `<button type="button" data-action="${action}" ${attrs}>${label}</button>`;
const active = selected => selected ? 'class="selected" aria-current="true"' : '';
const disabled = condition => condition ? 'disabled' : '';
const icons = {
  play: '<path d="m6 4 12 8-12 8z"/>',
  pause: '<path d="M8 5v14m8-14v14"/>',
  back: '<path d="m15 5-7 7 7 7"/>',
  next: '<path d="m9 5 7 7-7 7"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5zm9 10-9 5-9-5m18 5-9 5-9-5"/>',
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${icons[name]}</svg>`;

function plateShape(x, y, color, lit, movement = '') {
  return `<g transform="translate(${x} ${y})"><g class="${movement}">
    ${lit ? '<ellipse cy="5" rx="105" ry="33" fill="none" stroke="#4c63de" stroke-width="2" stroke-dasharray="4 5"/>' : ''}
    <path d="M-90 0q12 30 90 30T90 0" fill="${color}" stroke="#26395f" stroke-width="1.5"/>
    <ellipse rx="90" ry="24" fill="${color}" stroke="#26395f" stroke-width="1.5"/>
    <ellipse rx="56" ry="13" fill="none" stroke="#26395f" stroke-opacity=".26"/>
    </g></g>`;
}

function plateDiagram(beat) {
  const topY = beat.plates === 2 ? 114 : 157;
  const label = beat.tag && !beat.tag.startsWith('后') ? `
    <path d="M331 ${topY}h48" stroke="#4357c2" stroke-width="1.5"/>
    <circle cx="331" cy="${topY}" r="3" fill="#4357c2"/>
    <text x="389" y="${topY + 5}" class="plot-label">栈顶</text>` : '';
  return `<svg viewBox="0 0 540 245" class="plot" role="img" aria-label="${beat.plates} 只盘子${beat.focus === 'removed' ? '，后放的盘子已从顶端取走' : ''}">
    <ellipse cx="232" cy="193" rx="143" ry="28" fill="#d8dfe8"/>
    ${plateShape(232, 157, '#aaddc8', beat.plates === 1 && beat.focus !== 'removed', beat.plates === 1 && beat.motion === 'place' ? 'arrive' : '')}
    ${beat.plates === 2 ? plateShape(232, 114, '#ffcf97', true, beat.motion === 'place' ? 'arrive' : '') : ''}
    ${beat.focus === 'removed' ? `
      <path d="M308 123q32-6 50-29" stroke="#a0652c" stroke-dasharray="5 4" fill="none"/>
      ${plateShape(396, 66, '#ffcf97', true, beat.motion === 'lift' ? 'leave-plate' : '')}` : ''}
    ${label}
  </svg>`;
}

function stackDiagram(frame, beat = {}) {
  const tiles = Array.from({ length: 3 }, (_, index) => {
    const value = frame.values[index];
    const isTop = frame.top !== null && index === frame.values.length - 1;
    const isLeaving = beat.focus === 'removed' && index === frame.values.length;
    return `<g transform="translate(164 ${166 - index * 55})">
      <g class="${isTop && beat.motion === 'place' ? 'arrive' : ''}">
        <rect width="148" height="43" rx="8" fill="${value === undefined ? '#e7ecf6' : value === 8 ? '#ffd8ad' : '#c5e9da'}"
          stroke="${isTop ? '#495ed7' : '#9aa9c2'}" stroke-width="${isTop ? 2 : 1}" ${value === undefined ? 'stroke-dasharray="4 4"' : ''}/>
        <text x="-12" y="27" text-anchor="end" class="plot-index">[${index}]</text>
        <text x="74" y="30" text-anchor="middle" class="plot-value">${value ?? ''}</text>
      </g>
      ${isTop ? '<path d="M148 22h24" stroke="#495ed7"/><text x="180" y="27" class="plot-label">栈顶 ' + frame.top + '</text>' : ''}
      ${isLeaving ? '<path d="M150 5q28-32 65-36" stroke="#a0652c" stroke-dasharray="4 4" fill="none"/>' : ''}
    </g>`;
  }).join('');
  const output = frame.popped !== null && beat.focus === 'removed' ? `<g transform="translate(376 26)"><g class="${beat.motion === 'lift' ? 'leave-value' : ''}">
    <rect width="116" height="62" rx="10" fill="#ffdbb2" stroke="#ad7141"/>
    <text x="12" y="21" class="plot-index">已取出 · value</text>
    <text x="12" y="49" class="plot-value">${frame.popped}</text>
  </g></g>` : '';
  return `<svg viewBox="0 0 540 245" class="plot" role="img" aria-label="从底到顶 ${escapeText(JSON.stringify(frame.values))}${output ? '，取出 ' + frame.popped : ''}">
    ${tiles}${output}
    <text x="238" y="232" text-anchor="middle" class="plot-index">栈底</text>
  </svg>`;
}

function lessonNav() {
  return `<aside class="rail"><div class="rail-heading">场景目录</div>
    <ol class="rail-list">${lesson.scenes.map((item, index) => `<li>${button(
      'scene-' + index,
      `<span class="rail-number">${String(index + 1).padStart(2, '0')}</span><span>${item.title}</span>`,
      active(index === sceneIndex),
    )}</li>`).join('')}</ol>
    <div class="goal"><small>学习目标</small><p>${lesson.goal}</p></div>
  </aside>`;
}

function player() {
  const beat = cue();
  const playing = timer !== null;
  const playLabel = beat.practice ? '讲解已结束' : playing ? '暂停' : hasStarted ? '继续讲解' : '开始讲解';
  const nextScene = atSceneEnd() && hasNextScene();
  const nextLabel = beat.practice ? '进入随堂练习' : nextScene ? '下一幕' : '下一步';
  const labelled = label => `aria-label="${label}" title="${label}"`;
  return `<div class="player" role="group" aria-label="课堂播放控制">
    <div class="player-steps">
      ${button('prev-cue', icon('back'), `class="player-icon previous" ${labelled('上一步')} ${disabled(cueIndex === 0)}`)}
      ${button('play', icon(playing ? 'pause' : 'play'), `class="player-icon play-toggle" ${labelled(playLabel)} ${disabled(beat.practice)}`)}
      ${button('next-cue', beat.practice || nextScene ? nextLabel + icon('arrow') : icon('next'),
        `class="${beat.practice || nextScene ? 'player-next' : 'player-icon'}" ${labelled(nextLabel)}
          ${disabled(atSceneEnd() && !nextScene && !beat.practice)}`)}
    </div>
    ${beat.code ? button('class-code', '查看这一步的代码 <span aria-hidden="true">↗</span>', 'class="plain"') : ''}
  </div>`;
}

function classroom() {
  const current = scene();
  const beat = cue();
  const frame = course.frames[beat.frame];
  const animation = animateCue ? beat : { ...beat, motion: null };
  const stageLabel = beat.tag ?? frame?.operation;
  return `<div class="view-title"><div><small>数据结构 / 线性结构</small><h1>栈与后进先出</h1></div></div>
    <div class="class-layout">
      ${lessonNav()}
      <section class="stage-card" aria-labelledby="scene-title">
        <div class="stage-title"><span>第 ${sceneIndex + 1} 幕</span><h2 id="scene-title">${current.title}</h2></div>
        <div class="stage-plot" data-scene="${current.id}" data-cue="${cueIndex}">
          ${stageLabel ? `<div class="stage-caption"><span class="term ${frame ? 'mono' : ''}">${stageLabel}</span>
            ${frame ? `<span class="mono">count = ${frame.values.length}</span>` : ''}</div>` : ''}
          ${current.material === 'plates' ? plateDiagram(animation) : stackDiagram(frame, animation)}
        </div>
        <div class="teacher">
          <span class="teacher-name"><span class="teacher-icon">${icon('layers')}</span>启智导师</span>
          <p class="speech" aria-live="polite">${beat.say}</p>
        </div>
        ${player()}
      </section>
    </div>`;
}

function listing(source, ranges, activeLines = []) {
  const lines = source.split('\n');
  return `<div class="listing">${ranges.map(([start, end]) =>
    lines.slice(start - 1, end).map((line, index) => {
      const number = start + index;
      return `<div class="line ${activeLines.includes(number) ? 'current' : ''}"><span>${number}</span><code>${escapeText(line)}</code></div>`;
    }).join(''),
  ).join('<div class="line ellipsis"><span>⋮</span></div>')}</div>`;
}

// Logical values come from the trace. Physical slots persist until the code overwrites them.
let storage = [0, 0, 0];
const slotsByFrame = (course.frames ?? []).map(frame => {
  if (frame.operation.startsWith('push')) storage = storage.map((value, index) => frame.values[index] ?? value);
  return storage;
});

function arrayRow(index, label) {
  const frame = course.frames[index];
  return `<div class="array-row">
    <div><strong>${label}</strong><span class="mono">count = ${frame.values.length}</span></div>
    <div class="slots">${slotsByFrame[index].map((value, slot) => `<div class="slot ${slot < frame.values.length ? 'valid' : 'outside'}">
      <small>data[${slot}]</small><strong>${value}</strong><span>${slot < frame.values.length ? (slot === frame.values.length - 1 ? '有效 · 栈顶' : '有效') : (value === 0 ? '未使用' : '旧值 · 已出栈')}</span>
    </div>`).join('')}</div>
  </div>`;
}

function traceContent(example) {
  const index = traceFrames.get(example.id) ?? example.frame;
  const frame = course.frames[index];
  const lastIndex = course.frames.length - 1;
  return `<div class="trace-controls" aria-label="选择演示帧">
      ${button('prev-frame', '上一步', disabled(index === 0))}
      ${course.frames.map((item, step) => button('frame-' + step, step === 0 ? '空栈' : item.operation, active(step === index))).join('')}
      ${button('next-frame', '下一步', disabled(index === lastIndex))}
      ${button('reset-frame', '重置')}
    </div>
    <div class="trace-state">
      ${stackDiagram(frame, { focus: frame.popped === null ? 'top' : 'removed' })}
      ${arrayRow(index, '底层数组')}
    </div>
    <p aria-live="polite">${escapeText(course.step_notes[index].note)}</p>`;
}

function handoutQuestion(question, answer, id) {
  return `<details class="handout-question" data-panel="faq-${id}" id="explain-${id}" tabindex="-1">
    <summary>${question}</summary><p>${escapeText(answer)}</p>
  </details>`;
}

function readingCase(example, text) {
  const { id, title, operation, line, range } = example;
  const highlights = highlightedCase === id ? [...example.highlights, line] : [];
  return `<section class="handout-topic" id="explain-${id}" tabindex="-1">
    <h3>${title}</h3>
    <p>${escapeText(text)}</p>
    ${id === 'pop' ? handoutQuestion('为什么数组里还留着 8？', 'pop() 只减少 count，并把旧栈顶的值写给调用者。data[1] 没有被清空，但下标 1 已在有效范围 data[0..count) 之外。', 'old-slot') : ''}
    <div class="code-panel">
      <div class="code-title"><strong>${operation}</strong><small>C · L${line}</small></div>
      ${listing(course.source, [range, [line, line]], highlights)}
    </div>
    ${traceAvailable ? `<details class="trace-disclosure" data-panel="trace-${id}" data-trace-case="${id}">
      <summary>查看逐帧演示</summary>
    </details>` : `<div class="trace-fallback">
      ${button('generate-trace', '生成逐帧演示')}
      <span role="status"></span>
    </div>`}
  </section>`;
}

function explanation() {
  const [top, limits, pop, push] = explanationTopics;
  const paragraphs = course.paragraphs.map(item => item.text);
  const pushStart = paragraphs[4].indexOf('帧 f4');
  const opening = lesson.scenes[0].cues.map(item => item.say).join('');
  const operations = lesson.scenes[1].cues.map(item => item.say).join('');
  return `<header class="view-title reading-heading">
    <div><small>讲解详解</small><h1>栈与后进先出</h1></div>
    ${button('classroom', '← 返回课堂')}
  </header>
  <div class="class-layout">
    <nav class="rail handout-nav" aria-labelledby="handout-nav-title">
      <div id="handout-nav-title" class="rail-heading">讲义目录</div>
      <ul class="rail-list">
        <li><a href="#knowledge">一、核心知识</a></li>
        <li><a href="#case-study">二、详细案例</a></li>
        <li><a href="#lesson-summary">三、小结</a></li>
      </ul>
    </nav>
    <article class="study-card handout">
      <section class="handout-section" id="knowledge" aria-labelledby="knowledge-title" tabindex="-1">
        <h2 id="knowledge-title">一、核心知识</h2>
        <section class="handout-topic">
          <h3>1.1 从一摞盘子理解后进先出</h3>
          <p>${escapeText(opening)}</p>
        </section>
        <section class="handout-topic">
          <h3>1.2 栈顶、入栈和出栈</h3>
          <p>${escapeText(operations)}</p>
          <p>${escapeText(paragraphs[1])}</p>
          ${handoutQuestion(top.title, paragraphs[0], top.id)}
          ${handoutQuestion(limits.title, paragraphs[2], limits.id)}
        </section>
      </section>
      <section class="handout-section" id="case-study" aria-labelledby="case-study-title" tabindex="-1">
        <h2 id="case-study-title">二、详细案例</h2>
        <section class="handout-topic">
          <h3>2.1 从空栈放入 3 和 8</h3><p>${escapeText(paragraphs[3])}</p>
          <div class="code-panel">
            <div class="code-title"><strong>初始化与入栈</strong><small>C · L22–25</small></div>
            ${listing(course.source, [[22, 25]])}
          </div>
        </section>
        ${readingCase(pop, paragraphs[4].slice(0, pushStart))}
        ${readingCase(push, paragraphs[4].slice(pushStart))}
        <p>${escapeText(paragraphs[5])}</p>
        <details class="program-disclosure" data-panel="program">
          <summary>查看完整 C 程序</summary>
          <div class="code-panel">${listing(course.source, [[1, course.source.trimEnd().split('\n').length]])}</div>
        </details>
      </section>
      <section class="handout-section handout-summary" id="lesson-summary" aria-labelledby="lesson-summary-title" tabindex="-1">
        <h2 id="lesson-summary-title">三、小结</h2><p>${escapeText(course.summary)}</p>
      </section>
    </article>
  </div>`;
}

function jumpToReading(id) {
  const section = document.getElementById(id);
  section?.focus({ preventScroll: true });
  section?.scrollIntoView({ block: 'start', behavior: 'instant', container: 'nearest' });
}

document.addEventListener('toggle', event => {
  const panel = event.target;
  if (!(panel instanceof HTMLDetailsElement) || !panel.open || !panel.dataset.traceCase) return;
  if (panel.querySelector('[data-trace]')) return;
  const example = explanationTopics.find(item => item.id === panel.dataset.traceCase);
  panel.insertAdjacentHTML('beforeend', `<div class="trace" data-trace="${example.id}">${traceContent(example)}</div>`);
}, true);

function stepTrace(trace, action) {
  const example = explanationTopics.find(item => item.id === trace.dataset.trace);
  const index = traceFrames.get(example.id) ?? example.frame;
  const steps = { 'prev-frame': index - 1, 'next-frame': index + 1, 'reset-frame': 0 };
  traceFrames.set(example.id, steps[action] ?? Number(action.slice(6)));
  trace.innerHTML = traceContent(example);
  const replacement = trace.querySelector(`[data-action="${action}"]:not(:disabled)`) ?? trace.querySelector('[aria-current=true]');
  replacement?.focus({ preventScroll: true });
}

function parseAnswer(value, expected) {
  const input = value.trim();
  if (Array.isArray(expected)) {
    const values = JSON.parse(input);
    if (!Array.isArray(values) || !values.every(Number.isSafeInteger)) throw new Error('请输入 JSON 整数数组，例如 [1,2]。');
    return values;
  }
  const integer = Number(input);
  if (!/^[+-]?\d+$/.test(input) || !Number.isSafeInteger(integer)) throw new Error('请输入一个整数。');
  return integer;
}

const matches = (value, expected) => JSON.stringify(value) === JSON.stringify(expected);

function practice() {
  const key = keys[question];
  const content = course.questions[key];
  const expected = course.transfer.questions[key].private_answer;
  const record = submissions[question];
  const confusedTops = key === 'first_pop' && record.answer === 6;
  return `<div class="view-title"><div><small>栈与后进先出</small><h1>随堂练习</h1></div></div>
    <div class="study-layout">
      <aside class="rail"><div class="rail-heading">练习目录</div><ol class="rail-list">${titles.map(
        (title, index) => `<li>${button('q-' + index, `<span class="rail-number">0${index + 1}</span><span>${title}${submissions[index].submitted ? (submissions[index].correct ? ' · 正确' : ' · 待订正') : ''}</span>`, active(index === question))}</li>`,
      ).join('')}</ol></aside>
      <article class="study-card">
        <div class="exercise-grid">
          <section>
            <small>第 ${question + 1} / ${keys.length} 题</small><h2>${titles[question]}</h2><p class="lead-text" id="stem">${escapeText(content.stem)}</p>
            <form id="attempt">
              <label for="answer">你的答案</label>
              <input id="answer" name="answer" aria-describedby="stem" value="${escapeText(record.draft)}" placeholder="${Array.isArray(expected) ? '例如 [1,2]' : '输入一个整数'}" autocomplete="off" required>
              <button type="submit" class="primary">提交答案</button>
              <p class="field-error" role="status"></p>
            </form>
            ${record.submitted ? `<div class="feedback" role="status" tabindex="-1">
              <strong>${record.correct ? '回答正确' : '再对照一次栈顶的变化'}</strong>
              ${confusedTops ? '<p>你填的 6 是取出后的新栈顶。题目问的是取出的值，请先看第一次 pop 之前的栈顶，再对比取完后留在最上面的是谁。</p>' : ''}
              <p>${escapeText(content.explanation)}</p>
              ${record.correct ? '' : button('review-' + (key === 'after_push' ? 'push' : 'pop'), key === 'after_push' ? '回看入栈这一步 →' : '回看出栈这一步 →')}
            </div>` : ''}
          </section>
          <section class="code-panel"><div class="code-title"><strong>变式练习代码</strong><small>C · main</small></div>${listing(course.transfer.source, [[21, 33]])}
            <details data-panel="code"><summary>查看函数定义</summary>${listing(course.transfer.source, [[1, 19]])}</details>
          </section>
        </div>
      </article>
    </div>`;
}

function render() {
  const previous = document.activeElement;
  const openPanels = Array.from(view.querySelectorAll('details[open]'), item => item.dataset.panel);
  const oldTab = view.dataset.tab;
  tabsElement.innerHTML = Object.entries(tabs).map(([id, label]) => button(id, label, active(id === tab))).join('');
  view.dataset.tab = tab;
  view.innerHTML = tab === 'classroom' ? classroom() : tab === 'reading' ? explanation() : practice();
  animateCue = false;
  if (oldTab === tab) view.querySelectorAll('details').forEach(item => { item.open = openPanels.includes(item.dataset.panel); });
  if (previous?.dataset.action && previous !== document.activeElement) {
    const root = previous.closest('#tabs') ? tabsElement : view;
    const replacement = Array.from(root.querySelectorAll('button')).find(item => item.dataset.action === previous.dataset.action && !item.disabled);
    replacement?.focus({ preventScroll: true });
  }
}

function pause() {
  if (timer === null) return;
  remaining = Math.max(0, deadline - performance.now());
  clearTimeout(timer);
  timer = null;
}

function selectScene(index) {
  pause();
  sceneIndex = index;
  cueIndex = 0;
  remaining = null;
}

function advance() {
  if (!atSceneEnd()) {
    cueIndex++;
    animateCue = true;
  } else if (hasNextScene()) {
    selectScene(sceneIndex + 1);
  }
}

function schedule() {
  const duration = remaining ?? cue().ms;
  if (duration === undefined) return;
  deadline = performance.now() + duration;
  timer = setTimeout(() => {
    timer = null;
    remaining = null;
    if (!atSceneEnd() || hasNextScene()) {
      advance();
      schedule();
    }
    render();
  }, duration);
}

function openCase(id) {
  pause();
  highlightedCase = id;
  traceFrames.delete(id);
  tab = 'reading';
}

document.addEventListener('click', event => {
  const readingLink = event.target.closest('.handout-nav a');
  if (readingLink) {
    event.preventDefault();
    jumpToReading(readingLink.hash.slice(1));
    return;
  }
  const control = event.target.closest('[data-action]');
  if (!control) return;
  const action = control.dataset.action;
  if (action === 'generate-trace') {
    control.nextElementSibling.textContent = '此离线原型暂未接入生成服务。';
    return;
  }
  const trace = control.closest('[data-trace]');
  if (trace) {
    stepTrace(trace, action);
    return;
  }
  const oldTab = tab;
  let targetCase;
  const enterPractice = action === 'next-cue' && cue().practice;
  if (enterPractice || Object.hasOwn(tabs, action)) {
    pause();
    tab = enterPractice ? 'practice' : action;
    if (tab === 'reading' && oldTab !== 'reading') highlightedCase = undefined;
  } else if (action === 'play') {
    if (timer !== null) {
      pause();
    } else {
      hasStarted = true;
      schedule();
    }
  } else if (action === 'prev-cue' || action === 'next-cue') {
    pause();
    remaining = null;
    if (action === 'next-cue') advance();
    else cueIndex--;
  } else if (action.startsWith('scene-')) {
    selectScene(Number(action.slice(6)));
  } else if (action === 'class-code' || action.startsWith('review-')) {
    targetCase = action === 'class-code' ? scene().topic : action.slice('review-'.length);
    openCase(targetCase);
  } else if (action.startsWith('q-')) {
    question = Number(action.slice(2));
  }
  render();
  if (targetCase) {
    jumpToReading('explain-' + targetCase);
  } else if (oldTab !== tab) {
    window.scrollTo({ top: 0, behavior: 'instant' });
    if (tab === 'classroom') view.querySelector('[data-action=class-code]')?.focus({ preventScroll: true });
  }
  if (enterPractice) tabsElement.querySelector('[data-action=practice]').focus();
});

document.addEventListener('input', event => {
  const input = event.target;
  if (input.id === 'answer') {
    const record = submissions[question];
    record.draft = input.value;
    record.submitted = false;
    view.querySelector('.feedback')?.remove();
    view.querySelector('.field-error').textContent = '';
    view.querySelector('[data-action="q-' + question + '"] span:last-child').textContent = titles[question];
  }
});

document.addEventListener('submit', event => {
  if (event.target.id !== 'attempt') return;
  event.preventDefault();
  const record = submissions[question];
  const expected = course.transfer.questions[keys[question]].private_answer;
  try {
    record.answer = parseAnswer(record.draft, expected);
  } catch {
    view.querySelector('.field-error').textContent = Array.isArray(expected) ? '请输入 JSON 整数数组，例如 [1,2]。' : '请输入一个整数。';
    event.target.querySelector('input').focus();
    return;
  }
  record.correct = matches(record.answer, expected);
  record.submitted = true;
  render();
  view.querySelector('.feedback').focus({ preventScroll: true });
});

render();
if (tab === 'reading' && initialTopic) jumpToReading('explain-' + initialTopic.id);
