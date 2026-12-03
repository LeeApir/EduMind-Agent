export function headInsertion(outline, goal) {
  if (outline.widgetType !== 'code' || !/^c$/i.test(outline.widgetOutline?.language)
      || !/头插|head insertion|insert(?:ion)? at (?:the )?head/i.test(goal)) return null;
  const separator = /\s*(?:,|，|、|和|与|and|then)\s*/i;
  const sequence = /(?:插入|\binsert)\s*([-+]?\d+(?:\s*(?:,|，|、|和|与|and|then)\s*[-+]?\d+)*)(?![\d.])/i;
  const match = goal.match(sequence);
  if (!match) return null;
  const values = match[1].split(separator).map(Number);
  if (values.length > 8 || values.some(value =>
    !Number.isInteger(value) || value < -2147483648 || value > 2147483647)) return null;
  return { kind: 'head_insertion', values };
}

export function widgetData(outline, goal, content) {
  if (!content?.html || content.widgetType !== outline.widgetType) return null;
  return headInsertion(outline, goal);
}

export function widgetActionInput(data, widgetType) {
  return {
    widgetType,
    widgetConfig: { type: widgetType, ...data },
    html: '<button id="assign-next">node-&gt;next = head</button>'
      + '<button id="assign-head">head = node</button>'
      + '<button id="retry">重试本次插入</button><output id="chain">当前链表</output>',
  };
}

export function dataOnlyWidget(scene, data) {
  const { id, outlineId, stageId, type, title, order, content, actions } = scene;
  if (actions.some(action => action.type !== 'speech')) throw new Error('Unsupported widget action');
  return {
    id, outlineId, stageId, type, title, order,
    content: { type, widgetType: content.widgetType, data },
    actions: actions.map(({ id, type, text }) => ({ id, type, text })),
  };
}
