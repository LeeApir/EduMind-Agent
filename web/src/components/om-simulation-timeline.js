/* Trusted comparison animation for the isolated OpenMAIC widget document. */
globalThis.createOmSimulationTimeline = function (panel, toggle, options, comparison) {
  const add = (parent, tag, className, text = '') => {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    parent.append(element);
    return element;
  };
  const duration = 3600;
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const formatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });
  const colors = ['#7741d8', '#26788d', '#b15326', '#267455'];
  const heading = add(panel, 'header', 'simulation-stage-heading');
  add(heading, 'h2', '', '仿真结果对比');
  const phaseStatus = add(heading, 'span', 'simulation-run-state', '准备就绪');
  phaseStatus.setAttribute('role', 'status');
  const plot = add(panel, 'div', 'simulation-plot');
  const tracks = add(plot, 'ul', 'simulation-tracks');
  tracks.setAttribute('aria-label', '各选项的示意结果');
  const rows = options.map(({ label, value }, index) => {
    const row = add(tracks, 'li', 'simulation-track');
    const labelLine = add(row, 'div', 'simulation-track-heading');
    add(labelLine, 'span', 'simulation-track-label', label);
    const result = add(labelLine, 'strong', 'simulation-track-value');
    const canvas = add(row, 'canvas', 'simulation-track-canvas');
    canvas.setAttribute('aria-hidden', 'true');
    return { row, result, canvas, context: canvas.getContext('2d'), value, color: colors[index % colors.length] };
  });
  const axis = add(plot, 'div', 'simulation-axis');
  add(axis, 'span', '', '0');
  const endpoint = add(axis, 'span', '');
  let values = [];
  let scale = 1;
  let selected;
  let elapsed = 0;
  let started = 0;
  let frame;
  let phase = 'ready';

  const states = {
    ready: ['准备就绪', '启动'],
    running: ['演示中', '暂停'],
    paused: ['已暂停', '继续'],
    ended: ['演示完成', '再演示一次'],
  };

  function setPhase(next) {
    phase = next;
    panel.dataset.runState = next;
    [phaseStatus.textContent, toggle.textContent] = states[next];
  }

  function draw() {
    const largest = Math.max(0, ...values);
    rows.forEach(({ row, canvas, context, value, color }, index) => {
      const total = values[index] ?? 0;
      const extent = total / scale;
      const completion = total === 0
        ? Number(phase === 'ended')
        : Math.min(1, elapsed / duration * largest / total);
      const shown = reducedMotion.matches ? Number(completion === 1) : completion;
      row.dataset.progress = String(Math.round(completion * 100));
      if (!context) return;

      const width = canvas.width;
      const height = canvas.height;
      const y = height / 2;
      const start = 10;
      const plotWidth = Math.max(0, width - start * 2);
      const end = start + plotWidth * extent;
      const playhead = start + plotWidth * extent * shown;
      const barHeight = height * .36;
      context.clearRect(0, 0, width, height);
      context.fillStyle = '#eef0fa';
      for (let tick = 0; tick <= 8; tick++) {
        const x = start + tick * plotWidth / 8;
        context.fillRect(x, 0, 1, height);
      }
      context.strokeStyle = '#d7dbed';
      context.beginPath();
      context.moveTo(start, y);
      context.lineTo(width - start, y);
      context.stroke();
      context.fillStyle = color;
      context.globalAlpha = 0.18;
      context.fillRect(start, y - barHeight / 2, end - start, barHeight);
      context.globalAlpha = 1;
      context.fillRect(start, y - barHeight / 2, playhead - start, barHeight);

      context.fillStyle = '#fff';
      for (let segment = 1; segment <= 5; segment++) {
        const x = start + (end - start) * segment / 6;
        if (x >= playhead) break;
        context.fillRect(x, y - barHeight / 2, 1, barHeight);
      }
      context.beginPath();
      context.arc(phase === 'ready' ? end : playhead, y, value === selected ? 6 : 4.5, 0, 2 * Math.PI);
      context.fillStyle = color;
      context.fill();
      context.strokeStyle = '#fff';
      context.lineWidth = 2;
      context.stroke();
      context.lineWidth = 1;
    });
  }

  function resize() {
    for (const { canvas } of rows) {
      const width = Math.round(canvas.clientWidth);
      const height = Math.round(canvas.clientHeight);
      if (width < 40 || height < 24) continue;
      if (canvas.width !== width) canvas.width = width;
      if (canvas.height !== height) canvas.height = height;
    }
    draw();
  }
  new ResizeObserver(resize).observe(panel);

  function tick(now) {
    elapsed = Math.min(duration, now - started);
    if (elapsed === duration) setPhase('ended');
    else frame = requestAnimationFrame(tick);
    draw();
  }

  toggle.addEventListener('click', () => {
    if (phase === 'running') {
      cancelAnimationFrame(frame);
      setPhase('paused');
      return;
    }
    if (values.every(value => value === 0)) {
      setPhase('ended');
      draw();
      return;
    }
    if (phase === 'ended') elapsed = 0;
    started = performance.now() - elapsed;
    setPhase('running');
    frame = requestAnimationFrame(tick);
  });

  return {
    update(nextValues, nextSelected, reset) {
      const changed = nextValues.length !== values.length || nextSelected !== selected
        || nextValues.some((value, index) => value !== values[index]);
      if (!changed && !reset) return;
      cancelAnimationFrame(frame);
      elapsed = 0;
      values = nextValues;
      selected = nextSelected;
      const max = Math.max(1, ...nextValues);
      const step = 10 ** Math.floor(Math.log10(max)) / 2;
      scale = Math.ceil(max / step) * step;
      endpoint.textContent = `${formatter.format(scale)} ${comparison.unit}`.trimEnd();
      rows.forEach(({ row, result, value }, index) => {
        result.textContent = `${formatter.format(nextValues[index])} ${comparison.unit}`.trimEnd();
        if (selected === value) row.setAttribute('aria-current', 'true');
        else row.removeAttribute('aria-current');
      });
      setPhase('ready');
      resize();
    },
  };
};
