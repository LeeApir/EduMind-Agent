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

const identifier = /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/;
const arrayOf = (value, low, high) => Array.isArray(value) && value.length >= low && value.length <= high;
const text = (value, low, high) => typeof value === 'string' && value.trim().length >= low && value.length <= high;
const numeric = value => Number.isFinite(value) && Math.abs(value) <= 1000000;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

export function supportsWidget(outline, goal) {
  return (['simulation', 'diagram'].includes(outline.widgetType) && object(outline.widgetOutline)) || Boolean(headInsertion(outline, goal));
}

function simulationData(config) {
  if (config?.type !== 'simulation' || !text(config.concept, 1, 256)
      || !text(config.description ?? '', 0, 1000) || !arrayOf(config.variables, 1, 8)
      || !arrayOf(config.presets ?? [], 0, 8)) return null;
  const limits = new Map();
  for (const variable of config.variables) {
    if (!object(variable)) return null;
    const { name, label, min, max, default: initial, unit = '' } = variable;
    if (typeof name !== 'string' || !identifier.test(name) || limits.has(name) || !text(label, 1, 100)
        || ![min, max, initial].every(numeric) || min >= max || initial < min || initial > max
        || !text(unit, 0, 24)) return null;
    limits.set(name, { name, label, min, max, default: initial, unit });
  }
  const presets = [];
  for (const preset of config.presets ?? []) {
    if (!text(preset?.name, 1, 100) || !object(preset.variables)) return null;
    const pairs = Object.entries(preset.variables);
    if (!pairs.length || pairs.some(([name, value]) => {
      const range = limits.get(name);
      return !range || !numeric(value) || value < range.min || value > range.max;
    })) return null;
    presets.push({ name: preset.name, variables: Object.fromEntries(pairs) });
  }
  return {
    kind: 'simulation', concept: config.concept, description: config.description ?? '',
    variables: [...limits.values()], presets,
  };
}

function diagramData(config, outline) {
  if (config?.type !== 'diagram' || !arrayOf(config.nodes, 1, 12)
      || !arrayOf(config.edges, 0, 36) || !arrayOf(config.revealOrder, config.nodes.length, config.nodes.length)) {
    return null;
  }
  const nodes = new Map();
  for (const node of config.nodes) {
    if (!object(node)) return null;
    const { id, label, icon = '', details = '' } = node;
    if (typeof id !== 'string' || !identifier.test(id) || nodes.has(id) || !text(label, 1, 100)
        || !text(icon, 0, 16) || !text(details, 0, 1000)) return null;
    nodes.set(id, { id, label, icon, details });
  }
  const prescribed = outline.nodes ?? [];
  if (!Array.isArray(prescribed) || (prescribed.length && (
    prescribed.length !== nodes.size || new Set(prescribed.map(node => node?.id)).size !== nodes.size
    || prescribed.some(node => !nodes.has(node?.id) || ['label', 'icon', 'details'].some(
      key => node[key] !== undefined && node[key] !== nodes.get(node.id)[key],
    ))
  ))) return null;
  if (!prescribed.length && Number.isInteger(outline.nodeCount) && outline.nodeCount < nodes.size) return null;
  if (new Set(config.revealOrder).size !== nodes.size
      || config.revealOrder.some(id => !nodes.has(id))) return null;

  const pairs = new Set();
  const connected = new Map([...nodes.keys()].map(id => [id, []]));
  const edges = [];
  for (const edge of config.edges) {
    if (!object(edge)) return null;
    const { from, to, label = '' } = edge;
    const key = `${from}/${to}`;
    if (!nodes.has(from) || !nodes.has(to) || from === to || pairs.has(key) || !text(label, 0, 100)) return null;
    pairs.add(key);
    connected.get(from).push(to);
    connected.get(to).push(from);
    edges.push({ from, to, label });
  }
  if (prescribed.some(node => node.parentId && !pairs.has(`${node.parentId}/${node.id}`))) return null;
  const seen = new Set([config.revealOrder[0]]);
  for (const id of seen) for (const neighbour of connected.get(id)) seen.add(neighbour);
  if (seen.size !== nodes.size) return null;
  return { kind: 'diagram', nodes: [...nodes.values()], edges, revealOrder: config.revealOrder };
}

export function widgetData(outline, goal, content) {
  if (!content?.html || content.widgetType !== outline.widgetType) return null;
  if (outline.widgetType === 'simulation') return simulationData(content.widgetConfig);
  if (outline.widgetType === 'diagram') return diagramData(content.widgetConfig, outline.widgetOutline);
  return headInsertion(outline, goal);
}

function widgetInventory(data) {
  if (data.kind === 'simulation') {
    return data.variables.map(({ name }) => `<input id="variable-${name}" type="range">`).join('');
  }
  if (data.kind === 'diagram') {
    return data.nodes.map(({ id }) => `<button id="node-${id}">图节点</button>`).join('');
  }
  return '<button id="assign-next">node-&gt;next = head</button>'
    + '<button id="assign-head">head = node</button>'
    + '<button id="retry">重试本次插入</button><output id="chain">当前链表</output>';
}

export function widgetActionInput(data, widgetType) {
  return { widgetType, widgetConfig: { type: widgetType, ...data }, html: widgetInventory(data) };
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
