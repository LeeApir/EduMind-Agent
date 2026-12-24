const escapeText = value => String(value).replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[char]);

function binarySearchDiagram(course, index, animate = false) {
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
