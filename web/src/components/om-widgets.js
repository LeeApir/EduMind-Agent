(() => {
  const { id: sceneId, title, data } = JSON.parse(document.getElementById('widget-data').textContent);
  document.getElementById('widget-title').textContent = title;
  const exercise = document.getElementById('exercise');
  const status = document.getElementById('status');

  function append(parent, tag, text, id) {
    const node = document.createElement(tag);
    if (id) node.id = id;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function headInsertion(values) {
    const chain = [];
    let step = 0;
    let first = null;
    let wrong = false;
    const prompt = append(exercise, 'p', '');
    const diagram = append(exercise, 'p', '', 'chain');
    const actions = append(exercise, 'div', '');
    const next = append(actions, 'button', 'node->next = head', 'assign-next');
    const head = append(actions, 'button', 'head = node', 'assign-head');
    const retry = append(actions, 'button', '重试本次插入', 'retry');
    const hint = append(exercise, 'p', '先保留旧表头，再让 head 指向新节点。', 'pointer-hint');
    hint.hidden = true;

    function render() {
      const value = values[step];
      const complete = step === values.length;
      prompt.textContent = complete ? '已完成全部头插' : `当前新节点 ${value}`;
      const reachable = [ ...chain, 'NULL' ].join(' → ');
      diagram.textContent = wrong ? `head → ${value} ↺` : first === 'head' ? `head → ${value}` : `head → ${reachable}`;
      if (first === 'next') diagram.textContent += ` | node(${value})->next → ${reachable}`;
      next.disabled = complete || wrong || first === 'next';
      head.disabled = complete || wrong || first === 'head';
      retry.hidden = !wrong;
    }

    function assign(pointer) {
      if (!first) {
        first = pointer;
        status.textContent = pointer === 'next'
          ? '新节点已连接原来的表头。' : 'head 已指向新节点，原表头地址未保留。';
      } else if (first === 'next') {
        chain.unshift(values[step++]);
        first = null;
        status.textContent = '插入成功。';
      } else {
        wrong = true;
        status.textContent = '新节点的 next 指向自己，形成自环，原链表从 head 不可达。';
      }
      render();
    }
    next.addEventListener('click', () => assign('next'));
    head.addEventListener('click', () => assign('head'));
    retry.addEventListener('click', () => {
      first = null;
      wrong = false;
      status.textContent = '已恢复本次插入前的链表。';
      render();
      next.focus();
    });
    render();
    return {
      targets: [next, head, diagram, hint],
      applyState(state) {
        if (!Object.entries(state).every(([key, value]) =>
          ['showHint', 'reset'].includes(key) && typeof value === 'boolean')) return false;
        if (state.reset) {
          chain.length = 0;
          step = 0;
          first = null;
          wrong = false;
          status.textContent = '';
          render();
        }
        if (typeof state.showHint === 'boolean') hint.hidden = !state.showHint;
        return true;
      },
    };
  }

  function simulation(config) {
    const comparison = config.comparison;
    const rail = comparison ? append(exercise, 'aside', '') : exercise;
    const comparisonInput = comparison && config.variables.find(variable => variable.name === comparison.input);
    if (comparison) {
      exercise.className = 'simulation-layout';
      rail.className = 'simulation-controls';
      rail.prepend(document.getElementById('widget-title'));
      append(rail, 'p', `调整「${comparisonInput.label}」，启动演示以比较各选项。`);
    } else if (config.description) {
      append(rail, 'p', config.description);
    }
    const controls = new Map();
    const targets = [];
    for (const variable of config.variables) {
      const { name, label, min, max, default: initial, unit, options } = variable;
      const row = append(rail, 'div', '');
      row.className = 'simulation-variable';
      const labelNode = append(row, 'label', label);
      const input = append(row, options ? 'select' : 'input', '', `variable-${name}`);
      labelNode.htmlFor = input.id;
      if (options) {
        for (const option of options) append(input, 'option', option.label).value = option.value;
      } else {
        input.type = 'range';
        input.min = min;
        input.max = max;
        input.step = 'any';
      }
      const result = append(row, 'output', '', `value-${name}`);
      result.htmlFor = input.id;
      const meter = options || comparison ? null : append(row, 'meter', '');
      if (options && comparison) result.classList.add('simulation-visually-hidden');
      if (meter) {
        meter.min = min;
        meter.max = max;
        meter.setAttribute('aria-label', label);
      }

      function render() {
        result.textContent = options
          ? input.selectedOptions[0].textContent
          : `${input.value}${comparison && unit ? ' ' : ''}${unit}`;
        if (meter) meter.value = input.valueAsNumber;
      }
      input.addEventListener('input', () => {
        render();
        renderComparison();
      });
      targets.push(input, result);
      controls.set(name, {
        initial,
        read: () => options ? input.value : input.valueAsNumber,
        accepts(value) {
          return options ? options.some(option => option.value === value)
            : Number.isFinite(value) && value >= min && value <= max;
        },
        set(value) {
          input.value = value;
          render();
        },
      });
      controls.get(name).set(initial);
    }

    let timeline;
    let toggle;
    let reset;
    const presets = config.presets.length ? append(rail, 'div', '') : rail;
    if (config.presets.length && comparison) {
      presets.className = 'simulation-presets';
      append(presets, 'h2', '预设');
    }
    for (const preset of config.presets) {
      const button = append(presets, 'button', preset.name);
      button.addEventListener('click', () => {
        if (applyState(preset.variables, true)) status.textContent = `已应用参数 ${preset.name}`;
      });
    }

    if (comparison) {
      const buttons = append(rail, 'div', '');
      buttons.className = 'simulation-buttons';
      toggle = append(buttons, 'button', '启动');
      reset = append(buttons, 'button', '重置');
      rail.append(status);
      const panel = append(exercise, 'section', '', 'simulation-comparison');
      const { options } = config.variables.find(variable => variable.name === comparison.choice);
      timeline = globalThis.createOmSimulationTimeline(panel, toggle, options, comparison);
      const details = append(panel, 'details', '');
      append(details, 'summary', '计算假设');
      append(details, 'p', `示意结果 = ${comparisonInput.label} × 各选项的示意系数。`);
      const otherVariables = config.variables.filter(variable => variable.name !== comparison.input && variable.name !== comparison.choice);
      if (otherVariables.length) {
        append(details, 'p', `「${otherVariables.map(variable => variable.label).join('」、「')}」为独立参数，未纳入这组计算。`);
      }
      if (config.description || comparison.note) {
        const original = append(panel, 'details', '');
        append(original, 'summary', '课件说明');
        if (config.description) append(original, 'p', config.description);
        append(original, 'p', comparison.label);
        if (comparison.note) append(original, 'p', comparison.note);
      }
      panel.append(document.getElementById('teacher-note'));
      reset.addEventListener('click', () => {
        for (const control of controls.values()) control.set(control.initial);
        status.textContent = '已恢复默认参数。';
        renderComparison(true);
      });
      document.addEventListener('keydown', event => {
        if (event.repeat || event.altKey || event.ctrlKey || event.metaKey
          || event.target?.closest?.('button, input, select, summary, textarea')) return;
        if (event.key === ' ') {
          event.preventDefault();
          toggle.click();
        } else if (event.key.toLowerCase() === 'r') reset.click();
      });
      targets.push(panel);
      renderComparison();
    }

    function renderComparison(resetAnimation = false) {
      if (!timeline) return;
      const amount = controls.get(comparison.input).read();
      const selected = controls.get(comparison.choice).read();
      timeline.update(comparison.rates.map(rate => amount * rate), selected, resetAnimation);
    }

    function applyState(state, resetAnimation = false) {
      const entries = Object.entries(state);
      if (entries.some(([name, value]) => !controls.get(name)?.accepts(value))) return false;
      for (const [name, value] of entries) controls.get(name).set(value);
      renderComparison(resetAnimation);
      return true;
    }

    return { targets, applyState };
  }

  function diagram(config) {
    const graph = append(exercise, 'div', '', 'diagram');
    const svg = (tag, parent, attributes) => {
      const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      parent.append(node);
      return node;
    };
    const board = svg('svg', graph, { 'aria-hidden': 'true' });
    const defs = svg('defs', board, {});
    const marker = svg('marker', defs, {
      id: 'edge-arrow', viewBox: '0 0 10 10', refX: '9', refY: '5',
      markerWidth: '5', markerHeight: '5', orient: 'auto',
    });
    svg('path', marker, { d: 'M 0 0 L 10 5 L 0 10 z' });
    const byId = new Map(config.nodes.map(node => [node.id, node]));
    const placed = new Map();
    const step = append(exercise, 'div', '');
    const back = append(step, 'button', '隐藏上一节点');
    const forward = append(step, 'button', '显示下一节点');
    const details = append(exercise, 'p', '', 'node-details');
    details.setAttribute('aria-live', 'polite');
    const relations = append(exercise, 'ul', '', 'diagram-edges');
    relations.setAttribute('aria-label', '当前连线');
    let visible = 1;
    let selected = config.revealOrder[0];

    config.revealOrder.forEach((id, index) => {
      const node = byId.get(id);
      const button = append(graph, 'button', [node.icon, node.label].filter(Boolean).join(' '), `node-${id}`);
      const x = index % 4 * 25 + 12.5;
      const y = Math.floor(index / 4) * 86 + 43;
      button.style.left = `${x}%`;
      button.style.top = `${y}px`;
      button.addEventListener('click', () => {
        selected = id;
        render();
      });
      placed.set(id, { button, index, x, y });
    });
    graph.style.height = `${Math.ceil(config.nodes.length / 4) * 86}px`;
    const links = config.edges.map(({ from, to, label }) => {
      const start = placed.get(from);
      const end = placed.get(to);
      const horizontal = start.y === end.y;
      const dx = horizontal ? Math.sign(end.x - start.x) * 7.9 : 0;
      const dy = horizontal ? 0 : Math.sign(end.y - start.y) * 24;
      const line = svg('line', board, {
        x1: `${start.x + dx}%`, y1: start.y + dy, x2: `${end.x - dx}%`, y2: end.y - dy,
        'marker-end': 'url(#edge-arrow)',
      });
      const text = append(relations, 'li', [byId.get(from).label, label ? `—${label}→` : '→', byId.get(to).label].join(' '));
      return { start, end, line, text };
    });

    function render() {
      for (const [id, { button, index }] of placed) {
        button.hidden = index >= visible;
        button.setAttribute('aria-pressed', String(id === selected));
      }
      for (const { start, end, line, text } of links) {
        const hidden = Math.max(start.index, end.index) >= visible;
        line.style.display = hidden ? 'none' : '';
        text.hidden = hidden;
      }
      details.textContent = byId.get(selected).details;
      back.disabled = visible <= 1;
      forward.disabled = visible >= config.nodes.length;
    }
    back.addEventListener('click', () => {
      visible--;
      if (placed.get(selected).index >= visible) selected = config.revealOrder[visible - 1];
      render();
    });
    forward.addEventListener('click', () => {
      selected = config.revealOrder[visible++];
      render();
    });
    render();
    function showNode(id) {
      const node = placed.get(id);
      if (!node) return false;
      visible = Math.max(visible, node.index + 1);
      selected = id;
      render();
      return true;
    }
    return {
      targets: [...placed.values()].map(node => node.button),
      reveal: target => showNode(target.id.slice('node-'.length)),
      applyState: state => Object.keys(state).length === 1 && showNode(state.node),
    };
  }

  const renderers = { head_insertion: headInsertion, simulation, diagram };
  const controls = renderers[data.kind]?.(data.kind === 'head_insertion' ? data.values : data);
  if (!controls) {
    status.textContent = '当前互动课件无法显示。';
    return;
  }
  const targets = new Map(controls.targets.map(node => [`#${node.id}`, node]));
  const note = document.getElementById('teacher-note');
  let highlighted;
  window.addEventListener('message', event => {
    if (event.source !== parent || event.data?.widgetSceneId !== sceneId) return;
    const { type, target, state, content } = event.data;
    if (content !== undefined && (typeof content !== 'string' || content.length > 300)) return;
    if (type === 'SET_WIDGET_STATE') {
      if (!state || typeof state !== 'object' || Array.isArray(state) || !Object.keys(state).length
          || !controls.applyState(state)) return;
    } else {
      const node = targets.get(target);
      if (!node) return;
      if (type === 'REVEAL_ELEMENT') {
        if (controls.reveal) controls.reveal(node);
        else node.hidden = false;
      } else if (type === 'HIGHLIGHT_ELEMENT' || type === 'ANNOTATE_ELEMENT') {
        highlighted?.removeAttribute('data-teacher-focus');
        node.setAttribute('data-teacher-focus', '');
        highlighted = node;
      } else return;
    }
    note.textContent = content ?? '';
  });
})();
