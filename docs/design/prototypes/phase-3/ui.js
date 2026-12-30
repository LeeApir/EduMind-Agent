import { courses, dimensions, levels, typeNames } from './data.js';
import { courseOf, topicName } from './model.js';

export const escape = (value) => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;',
})[char]);
export const icons = {
  menu:'M4 4h16v16H4z M9 4v16 M16 9l-3 3 3 3',
  home:'M3 10l9-7 9 7v10H3z M9 20v-7h6v7',
  book:'M3 5h5a4 4 0 0 1 4 4v12a4 4 0 0 0-4-4H3z M21 5h-5a4 4 0 0 0-4 4v12a4 4 0 0 1 4-4h5z',
  bookmark:'M6 4h12v16l-6-4-6 4z M9 8h6m-6 4h6',
  chart:'M3 4v16h18 M7 16v-4m5 4V8m5 8V5',
  sliders:'M4 7h16M4 17h16M8 4v6m8 4v6',
  arrow:'M19 12H5m6-6-6 6 6 6',
  right:'m9 6 6 6-6 6',
  check:'m5 12 4 4L19 6',
  close:'m6 6 12 12M18 6 6 18',
  spark:'M12 2l2.6 7.4L22 12l-7.4 2.6L12 22l-2.6-7.4L2 12l7.4-2.6z',
  target:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zm-5 0a4 4 0 1 1-8 0 4 4 0 0 1 8 0z',
  layers:'m12 3 9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  clip:'M6 5h12v16H6z M9 3h6v4H9z M9 12h6m-6 4h6',
};
export const icon = (name, size = 18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[name] || icons.right}"/></svg>`;
export const action = (label, name, value = '', className = 'secondary') =>
  `<button type="button" class="${className}" data-action="${name}" data-value="${escape(value)}">${label}</button>`;
export const link = (label, route, className = 'text-action') => `<a class="${className}" href="#${route}">${label}</a>`;
export const optionLetter = (index) => String.fromCharCode(65 + Number(index));
export const statusNames = { right:'✓ 正确', wrong:'✗ 错误', self:'待自评', blank:'未作答' };
export const status = (result) => `<span class="status ${result}">${statusNames[result]}</span>`;
export const levelBadge = (level) => {
  const [label, color, pale] = levels[level];
  return `<span class="level" style="--level:${color};--level-soft:${pale}"><i></i>${label}</span>`;
};
export function dateLabel(value) {
  return new Intl.DateTimeFormat('zh-CN', { month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit' }).format(new Date(value));
}
export function table(material) {
  if (!material) return '';
  return `<div class="table-wrap"><table class="matrix"><thead><tr>${material.headers.map(head => `<th scope="col">${head}</th>`).join('')}</tr></thead><tbody>${material.rows.map(row => `<tr><th scope="row">${row[0]}</th>${row.slice(1).map(cell => `<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
export function answerText(item, value) {
  if (value === undefined || value === '' || (Array.isArray(value) && !value.length)) return '未作答';
  if (!item.options) return escape(value);
  return (Array.isArray(value) ? value : [value]).map(index => `${optionLetter(index)}. ${escape(item.options[index])}`).join('、');
}
export function controls(item, value, editable, group) {
  if (item.options) {
    const selected = Array.isArray(value) ? value : [value];
    const type = item.type === 'multiple' ? 'checkbox' : 'radio';
    return `<fieldset class="options" aria-label="${escape(item.title)}">${item.options.map((option,index) => {
      const checked = selected.includes(String(index));
      return `<label class="option ${checked ? 'selected' : ''} ${editable ? '' : 'read-option'}">
        <input type="${type}" name="${group}" value="${index}" ${checked ? 'checked' : ''} ${editable ? '' : 'disabled'}>
        <span class="option-letter">${optionLetter(index)}.</span> <span>${option}</span></label>`;
    }).join('')}</fieldset>`;
  }
  if (!editable) return `<div class="own-answer"><small>我的回答</small><p>${answerText(item,value)}</p></div>`;
  return item.type === 'essay'
    ? `<textarea rows="4" maxlength="800" name="${group}" aria-label="${escape(item.title)}" placeholder="写下你的理解与理由">${escape(value)}</textarea>`
    : `<input class="fill-answer" type="text" inputmode="numeric" maxlength="40" name="${group}" value="${escape(value)}" aria-label="${escape(item.title)}" placeholder="填写数字">`;
}
export function attributes(item) {
  return `<div class="attributes">${dimensions.map(([label,...values],index) => {
    const value = item.attrs[index];
    return `<div><span>${label}</span><strong>${values[value-1]}</strong><span class="pips" aria-hidden="true">${'●'.repeat(value)}${'○'.repeat(3-value)}</span></div>`;
  }).join('')}</div>`;
}
export function explanation(item, book = false) {
  return `<div class="explanation">
    <div class="answer-key"><strong>${item.type === 'essay' ? '参考答案' : '正确答案'}</strong><span>${answerText(item,item.answer)}</span></div>
    <p class="explanation-copy"><strong>${book && item.type !== 'essay' ? '错误解析' : '答案解析'}</strong><br>${item.explanation}</p>
    <div class="topic-tags"><span>相关知识点</span>${item.topics.map(topic => courseOf(item) === 'banker'
      ? link(topicName(courseOf(item),topic), `analysis/${topic}`, 'topic-tag')
      : `<span class="topic-tag">${topicName(courseOf(item),topic)}</span>`).join('')}</div>
    ${attributes(item)}
  </div>`;
}
export function selectField(label, key, choices, value, scope) {
  const id = `picker-${scope}-${key}`;
  const selected = choices.find(([id]) => id === value) ?? choices[0];
  return `<div class="field select-field">
    <span id="${id}-label">${escape(label)}</span>
    <button type="button" id="${id}" class="select-trigger" role="combobox"
      data-picker="${scope}" data-key="${key}"
      aria-labelledby="${id}-label ${id}-value" aria-controls="${id}-menu" aria-expanded="false">
      <span id="${id}-value">${escape(selected[1])}</span>${icon('right',16)}
    </button>
    <div id="${id}-menu" class="select-menu" role="listbox" aria-labelledby="${id}-label" hidden>
      ${choices.map(([option,label], index) => `<div id="${id}-option-${index}" role="option" aria-selected="${selected[0]===option}" data-picker-choice="${escape(option)}"><span>${escape(label)}</span>${selected[0]===option ? icon('check',16) : ''}</div>`).join('')}
    </div>
  </div>`;
}
export const courseOptions = Object.entries(courses).map(([id,course]) => [id,course.name]);
export const topicOptions = course => [['','全部知识点'],...Object.entries(courses[course]?.topics || {}).map(([id,topic]) => [id,topic[0]])];
export const typeOptions = [['','全部题型'],...Object.entries(typeNames)];
export const questionNumber = item => String(Number(item.id.slice(1))).padStart(2,'0');

export function masteryRings(distribution, caption) {
  const total = distribution.reduce((sum,value) => sum+value,0);
  return `<div class="ring-chart"><svg viewBox="0 0 224 224" role="img" aria-label="${distribution.map((n,i)=>levels[i][0]+' '+n+' 个').join('，')}">
    ${distribution.map((n,i) => {
      const radius = 98 - i * 13;
      const [,color,pale] = levels[i];
      const circle = `cx="112" cy="112" r="${radius}" fill="none" stroke-width="8"`;
      return `<circle ${circle} stroke="${pale}"/>${n ? `<circle ${circle} stroke="${color}" pathLength="100" stroke-dasharray="${n/total*100} 100" stroke-linecap="round" transform="rotate(-90 112 112)"/>` : ''}`;
    }).join('')}
    <text x="112" y="108" class="ring-caption" text-anchor="middle">${caption}</text><text x="112" y="139" class="ring-number" text-anchor="middle">${total}</text>
  </svg></div>`;
}