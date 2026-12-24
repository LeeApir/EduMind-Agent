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
