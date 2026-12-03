(() => {
  const { title, data } = JSON.parse(document.getElementById('widget-data').textContent);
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
  }

  function simulation(config) {
    append(exercise, 'p', config.description);
    const controls = new Map();
    for (const { name, label, min, max, default: initial, unit } of config.variables) {
      const row = append(exercise, 'div', '');
      row.className = 'simulation-variable';
      const labelNode = append(row, 'label', label);
      const slider = append(row, 'input', '', `variable-${name}`);
      labelNode.htmlFor = slider.id;
      slider.type = 'range';
      slider.min = min;
      slider.max = max;
      slider.step = 'any';
      slider.value = initial;
      const result = append(row, 'output', '', `value-${name}`);
      result.htmlFor = slider.id;
      const meter = append(row, 'meter', '');
      meter.min = min;
      meter.max = max;
      meter.setAttribute('aria-label', label);

      function render() {
        result.textContent = `${slider.value}${unit}`;
        meter.value = slider.valueAsNumber;
      }
      slider.addEventListener('input', render);
      controls.set(name, value => {
        slider.value = value;
        render();
      });
      render();
    }
    for (const preset of config.presets) {
      const button = append(exercise, 'button', preset.name);
      button.addEventListener('click', () => {
        for (const [name, value] of Object.entries(preset.variables)) controls.get(name)(value);
        status.textContent = `已应用参数 ${preset.name}`;
      });
    }
  }

  if (data.kind === 'head_insertion') {
    headInsertion(data.values);
  } else if (data.kind === 'simulation') {
    simulation(data);
  } else {
    status.textContent = '当前互动课件无法显示。';
  }
})();
