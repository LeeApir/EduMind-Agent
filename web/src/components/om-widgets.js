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

  if (data.kind === 'head_insertion') {
    headInsertion(data.values);
  } else {
    status.textContent = '当前互动课件无法显示。';
  }
})();
