const params = new URLSearchParams(location.search);
const tabs = { classroom: '课堂', reading: '讲解详解', practice: '随堂练习' };
const keys = ['first_pop', 'after_push', 'pop_order', 'final_top'];
const titles = ['第一次出栈', '再次入栈', '出栈顺序', '最后的栈顶'];
const submissions = keys.map(() => ({ draft: '', submitted: false }));
const predictions = new Map();

const initialScene = lesson.scenes.findIndex(item => item.id === params.get('scene'));
let sceneIndex = Math.max(0, initialScene);
let cueIndex = Math.min(
  lesson.scenes[sceneIndex].cues.length - 1,
  Math.max(0, Number.parseInt(params.get('cue'), 10) || 0),
);
let tab = Object.hasOwn(tabs, params.get('view')) ? params.get('view') : 'classroom';
let topic = explanationTopics.find(item => item.id === params.get('topic')) ?? explanationTopics[0];
let frameIndex = params.has('step') ? Math.min(course.frames.length - 1, Math.max(0, Number.parseInt(params.get('step'), 10) || 0)) : topic.frame;
let question = 0;
let timer = null;
let deadline = 0;
let remaining = null;
let lastPlotCue = null;

const tabsElement = document.querySelector('#tabs');
const view = document.querySelector('#view');
const scene = () => lesson.scenes[sceneIndex];
const cue = () => scene().cues[cueIndex];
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
      ${isTop ? '<path d="M148 22h24" stroke="#495ed7"/><text x="180" y="27" class="plot-label">栈顶</text>' : ''}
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

function predictionForm(beat) {
  const record = predictions.get(scene().id);
  if (!beat.check) {
    if (!beat.reveal || !record?.fields) return '';
    return `<div class="prediction-result" role="status" tabindex="-1">
      <strong>${record.correct ? '预测正确' : '对照画面再想一步'}</strong>
      <dl>${record.fields.map((field, index) => `<div><dt>${field.label}</dt><dd>${escapeText(record.values[index])} ${record.matches[index] ? '✓' : '→ ' + field.answer}</dd></div>`).join('')}</dl>
    </div>`;
  }
  return `<form id="prediction" class="prediction">
    ${beat.check.map((field, index) => `<label for="prediction-${index}">${field.label}</label>
      <input id="prediction-${index}" name="prediction-${index}" value="${escapeText(record?.values[index] ?? '')}" required autocomplete="off">`).join('')}
    <button class="primary" type="submit">提交并揭晓</button>
  </form>`;
}

function classroom() {
  const current = scene();
  const beat = cue();
  const frame = course.frames[beat.frame];
  const animation = beat === lastPlotCue ? { ...beat, motion: null } : beat;
  lastPlotCue = beat;
  const canPlay = !beat.check && !(sceneIndex === lesson.scenes.length - 1 && cueIndex === current.cues.length - 1);
  return `<div class="view-title"><div><small>数据结构 / 线性结构</small><h1>栈与后进先出</h1></div></div>
    <div class="class-layout">
      ${lessonNav()}
      <div class="class-main">
        <div class="class-content">
          <section class="stage-card">
            <div class="stage-title"><span>第 ${sceneIndex + 1} 幕</span><h2>${current.title}</h2></div>
            <div class="stage-plot" data-scene="${current.id}" data-cue="${cueIndex}">
              ${current.material === 'plates' ? plateDiagram(animation) : stackDiagram(frame, animation)}
            </div>
            <div class="stage-caption">${beat.tag ? `<span class="term">${beat.tag}</span>` : ''}
              ${frame ? `<span class="term mono">${beat.check ? (current.id === 'predict-pop' ? 'pop() 前' : 'push(5) 前') : frame.operation}</span>
                <span class="mono">count = ${frame.values.length}</span>` : ''}
            </div>
          </section>
          <aside class="teacher">
            <div class="teacher-name"><span class="teacher-icon">${icon('layers')}</span><strong>启智导师</strong><span class="speech-status">${beat.check ? '等你预测' : beat.practice ? '本课结束' : timer ? '讲解中' : '已停留'}</span></div>
            <p class="speech" aria-live="polite">${beat.say}</p>
            ${predictionForm(beat)}
            <div class="teacher-links">
              ${current.topic ? button('class-code', '查看这一步的代码 <span aria-hidden="true">↗</span>', 'class="plain"') : ''}
              ${beat.practice ? button('practice', '进入变式练习 →', 'class="primary"') : ''}
            </div>
          </aside>
        </div>
        <div class="player" aria-label="课堂播放控制">
          ${button('prev-scene', icon('back') + '上一幕', disabled(sceneIndex === 0))}
          ${button('play', icon(timer ? 'pause' : 'play') + (timer ? '暂停' : '播放'), `class="primary" ${disabled(!canPlay)}`)}
          ${button('next-scene', '下一幕' + icon('next'), disabled(sceneIndex === lesson.scenes.length - 1))}
          <div class="cue-progress" aria-label="本幕讲解 ${cueIndex + 1} / ${current.cues.length}">${current.cues.map((_, index) => `<span class="${index <= cueIndex ? 'seen' : ''}"></span>`).join('')}</div>
          <span class="player-position">第 ${sceneIndex + 1} / ${lesson.scenes.length} 幕</span>
        </div>
      </div>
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
const slotsByFrame = course.frames.map(frame => {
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

function explanation() {
  const frame = course.frames[frameIndex];
  const isPop = topic.id === 'pop';
  const isPush = topic.id === 'push';
  const readings = [...course.paragraphs.map(item => item.text), course.summary];
  const overview = {
    top: 'count 只数有效元素。从下标 0 开始数，最后一个有效下标就是 count − 1。',
    pop: '第 16 行把 count 从 2 减到 1，第 17 行把 data[1] 的 8 交给 value。两行都没有改写数组槽位。此时有效范围只剩 data[0]，所以逻辑栈里只剩 3。',
    push: '入栈先写 data[count]，再把 count 加一。此时 count 原来是 1，5 覆盖 data[1] 的旧值 8，成为新栈顶。',
    limits: '满栈入栈、空栈出栈都会在守卫处返回 false，count 和数组保持原样。',
  }[topic.id];
  const fnRange = isPop ? [14, 19] : isPush ? [7, 12] : (topic.id === 'limits' ? [7, 19] : null);
  const highlights = [frame.line, ...(isPop ? [16, 17] : isPush ? [9, 10] : topic.id === 'limits' ? [8, 15] : [])];
  return `<div class="view-title"><div><small>栈与后进先出</small><h1>讲解详解</h1></div>${button('classroom', '← 返回课堂')}</div>
    <div class="study-layout">
      <aside class="rail"><div class="rail-heading">按问题查看</div><ul class="rail-list">${explanationTopics.map(
        item => `<li>${button('topic-' + item.id, item.title, active(item.id === topic.id))}</li>`,
      ).join('')}</ul></aside>
      <article class="study-card">
        <h2>${topic.title}</h2><p class="lead-text">${overview}</p>
        <div class="analysis-grid">
          <section class="array-panel" aria-label="底层数组">
            ${isPop ? arrayRow(2, 'pop() 前') + arrayRow(3, 'pop() 后') : isPush ? arrayRow(3, 'push(5) 前') + arrayRow(4, 'push(5) 后') : arrayRow(frameIndex, frame.operation)}
          </section>
          <section class="code-panel"><div class="code-title"><strong>对应 C 代码</strong><small>当前帧 · L${frame.line}</small></div>
            ${listing(course.source, [...(fnRange ? [fnRange] : []), [22, 27]], highlights)}
          </section>
        </div>
        <section class="trace"><div class="trace-heading"><strong>逐帧演示</strong><span class="mono">${frameIndex + 1} / ${course.frames.length} · L${frame.line}</span></div>
          <div class="trace-controls">
            ${button('prev-frame', '上一步', disabled(frameIndex === 0))}
            ${course.frames.map((item, index) => button('frame-' + index, index === 0 ? '空栈' : item.operation, active(index === frameIndex))).join('')}
            ${button('next-frame', '下一步', disabled(frameIndex === course.frames.length - 1))}
            ${button('reset-frame', '重置')}
          </div>
          <p aria-live="polite">${escapeText(course.step_notes[frameIndex].note)}</p>
          ${(isPop || isPush) && frameIndex !== topic.frame ? arrayRow(frameIndex, '当前选中帧') : ''}
        </section>
        <details data-panel="reading"><summary>展开原课讲解</summary>${topic.blocks.map(index => `<p>${escapeText(readings[index])}</p>`).join('')}</details>
        <details data-panel="code"><summary>查看完整 C 程序</summary><div class="code-panel">${listing(course.source, [[1, 29]], [frame.line])}</div></details>
      </article>
    </div>`;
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

function schedule() {
  if (cue().check) return;
  const duration = remaining ?? cue().ms;
  if (duration === undefined) return;
  deadline = performance.now() + duration;
  timer = setTimeout(() => {
    timer = null;
    remaining = null;
    if (cueIndex + 1 < scene().cues.length) cueIndex++;
    else if (sceneIndex + 1 < lesson.scenes.length) selectScene(sceneIndex + 1);
    schedule();
    render();
  }, duration);
}

function openTopic(id, index) {
  pause();
  topic = explanationTopics.find(item => item.id === id);
  frameIndex = index ?? topic.frame;
  tab = 'reading';
}

document.addEventListener('click', event => {
  const action = event.target.closest('[data-action]')?.dataset.action;
  if (!action) return;
  if (Object.hasOwn(tabs, action)) {
    pause();
    tab = action;
  } else if (action === 'play') {
    if (timer !== null) pause();
    else schedule();
  } else if (action === 'prev-scene' || action === 'next-scene') {
    const wasPlaying = timer !== null;
    selectScene(sceneIndex + (action === 'prev-scene' ? -1 : 1));
    if (wasPlaying) schedule();
  } else if (action.startsWith('scene-')) {
    selectScene(Number(action.slice(6)));
  } else if (action === 'class-code') {
    openTopic(scene().topic, cue().frame);
  } else if (action.startsWith('topic-') || action.startsWith('review-')) {
    openTopic(action.split('-')[1]);
  } else if (action === 'reset-frame') {
    frameIndex = 0;
  } else if (action.startsWith('frame-')) {
    frameIndex = Number(action.slice(6));
  } else if (action === 'prev-frame' || action === 'next-frame') {
    frameIndex += action === 'prev-frame' ? -1 : 1;
  } else if (action.startsWith('q-')) {
    question = Number(action.slice(2));
  }
  render();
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
  } else if (input.form?.id === 'prediction') {
    const record = predictions.get(scene().id) ?? { values: [] };
    record.values[Number(input.id.split('-')[1])] = input.value;
    predictions.set(scene().id, record);
  }
});

document.addEventListener('submit', event => {
  event.preventDefault();
  if (event.target.id === 'prediction') {
    const fields = cue().check;
    const values = Array.from(new FormData(event.target).values(), value => value.trim());
    const outcomes = fields.map(({ answer }, index) => {
      try {
        const expected = JSON.parse(answer);
        return matches(parseAnswer(values[index], expected), expected);
      } catch {
        return false;
      }
    });
    predictions.set(scene().id, { values, matches: outcomes, correct: outcomes.every(Boolean), fields });
    cueIndex++;
    render();
    view.querySelector('.prediction-result')?.focus({ preventScroll: true });
  } else if (event.target.id === 'attempt') {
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
  }
});

if (tab === 'classroom' && !params.has('scene') && !params.has('cue')) schedule();
render();
