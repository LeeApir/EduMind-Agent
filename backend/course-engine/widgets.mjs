import { codeLabTargets, codeLanguage } from './code-lab.mjs';
import { analyze } from 'eslint-scope';
import { createHash } from 'node:crypto';
import { inspectWidget, readConfig, supportedSimulationValue } from './simulation.mjs';

const headTopic = /头插|head insertion|insert(?:ion)? at (?:the )?head/i;

export function headInsertion(outline, goal) {
  if (outline.widgetType !== 'code' || !/^c$/i.test(outline.widgetOutline?.language)
      || !headTopic.test(goal)) return null;
  const scene = [outline.title, outline.description, outline.keyPoints].join(' ');
  if (!headTopic.test(scene) && !(/\bhead\b/i.test(scene) && /\bnext\b/i.test(scene)
      && /插入|\binsert/i.test(scene))) return null;
  const separator = /\s*(?:,|，|、|和|与|and|then)\s*/i;
  const sequence = /(?:插入|\binsert)\s*([-+]?\d+(?:\s*(?:,|，|、|和|与|and|then)\s*[-+]?\d+)*)/gi;
  const normalized = goal.normalize('NFKC');
  const [match, another] = normalized.matchAll(sequence);
  if (!match || another) return null;
  const tail = normalized.slice(match.index + match[0].length);
  const incompleteList = /^\s*(?:和|与|、|到|至|and\b|then\b|to\b|through\b|[-–—~]|,\s*[+-]?\.\d)/i;
  if (/^(?:[\w]|\.\d)/.test(tail) || incompleteList.test(tail)) return null;
  const values = match[1].split(separator).map(Number);
  if (values.length > 8 || values.some(value =>
    !Number.isInteger(value) || value < -2147483648 || value > 2147483647)) return null;
  return { kind: 'head_insertion', values };
}

const identifier = /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/;
const arrayOf = (value, low, high) => Array.isArray(value) && value.length >= low && value.length <= high;
const text = (value, low, high) => typeof value === 'string' && value.trim().length >= low && value.length <= high;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

export function supportsWidget(outline, goal, legacyCode) {
  return (['simulation', 'diagram'].includes(outline.widgetType) && object(outline.widgetOutline)) || (outline.widgetType === 'code' && (legacyCode
    ? Boolean(headInsertion(outline, goal)) : Boolean(codeLanguage(outline.widgetOutline?.language))));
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
  if (outline.widgetType === 'diagram') return diagramData(content.widgetConfig, outline.widgetOutline);
  return headInsertion(outline, goal);
}

const targetedActions = new Set(['widget_highlight', 'widget_annotation', 'widget_reveal']);

function targetIds(data) {
  if (data.kind === 'code_lab') return codeLabTargets;
  if (['simulation_html', 'widget_html'].includes(data.kind)) return data.targets;
  if (data.kind === 'simulation') {
    const controls = data.variables.flatMap(({ name }) => [`variable-${name}`, `value-${name}`]);
    if (data.comparison) controls.push('simulation-comparison');
    return controls;
  }
  if (data.kind === 'diagram') return data.nodes.map(({ id }) => `node-${id}`);
  return ['assign-next', 'assign-head', 'chain', 'pointer-hint'];
}

function stateGuide(data) {
  if (data.kind === 'diagram') return { node: data.revealOrder[0] };
  if (data.kind === 'simulation' || data.kind === 'simulation_html') {
    return Object.fromEntries(data.variables.map(({ name, default: value }) => [name, value]));
  }
  return { showHint: true };
}

export function widgetActionInput(data, widgetType) {
  if (data.kind === 'code_lab') {
    const html = targetIds(data).map(id => `<div id="${id}">${id}</div>`).join('');
    const { language, description, starterCode, hints } = data;
    return { widgetType, html, widgetConfig: { type: 'code', language, description, starterCode, hints } };
  }
  if (data.kind === 'widget_html' && data.messageProfile !== 'diagram-v1') {
    const html = targetIds(data).map(id => `<div id="${id}">${id}</div>`).join('');
    return { widgetType, html, widgetConfig: data.config };
  }
  if (data.kind === 'widget_html') {
    return { widgetType, html: data.html, widgetConfig: data.config };
  }
  const { html = targetIds(data).map(id => `<div id="${id}">${id}</div>`).join(''),
    eventHashes, teacherConfigWarning, ...config } = data;
  return { widgetType, widgetConfig: { type: widgetType, ...config, teacherStateExample: stateGuide(data) }, html };
}

function validState(data, state) {
  if (!object(state)) return false;
  if (data.kind === 'code_lab') return false;
  const pairs = Object.entries(state);
  if (!pairs.length) return false;
  if (data.kind === 'widget_html') return data.messageProfile === 'diagram-v1' && pairs.length <= 8 && pairs.every(
    ([key, value]) => data.config.revealOrder.includes(key) && typeof value === 'boolean');
  if (data.kind === 'diagram') return pairs.length === 1 && data.revealOrder.includes(state.node);
  if (data.kind === 'head_insertion') return pairs.every(([key, value]) =>
    ['showHint', 'reset'].includes(key) && typeof value === 'boolean');
  return pairs.every(([name, value]) => {
    const variable = data.variables.find(item => item.name === name);
    return supportedSimulationValue(variable, value);
  });
}

export class WidgetActionError extends Error {
  constructor(reason, field, action, type) {
    super(reason);
    this.diagnostic = {
      reason, field, ...(action === undefined ? {} : { action }),
      ...(['speech', 'widget_setState', ...targetedActions].includes(type) ? { action_type: type } : {}),
    };
  }
}

function widgetAction(data, action, index) {
  const { id, type, content, target, state } = action;
  if (type === 'speech') return { id, type, text: action.text };
  const stateAction = type === 'widget_setState';
  if (data.kind === 'code_lab' && !['widget_highlight', 'widget_annotation'].includes(type)) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'type', index + 1, type);
  }
  const fields = ['id', 'type', 'content', stateAction ? 'state' : 'target'];
  const position = index + 1;
  if (!stateAction && !targetedActions.has(type)) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'type', position, type);
  }
  if (Object.keys(action).some(key => !fields.includes(key))) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'actions', position, type);
  }
  if (content !== undefined && !text(content, 1, 300)) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'content', position, type);
  }
  if (stateAction && !validState(data, state)) {
    throw new WidgetActionError('INVALID_ACTION_STATE', 'state', position, type);
  }
  if (!stateAction && !targetIds(data).some(id => `#${id}` === target)) {
    throw new WidgetActionError('INVALID_ACTION_TARGET', 'target', position, type);
  }
  return { id, type, ...(stateAction ? { state } : { target }), ...(content === undefined ? {} : { content }) };
}

export function checkWidgetItems(raw) {
  let items;
  try {
    items = JSON.parse(raw.trim().replace(/^```(?:json)?\s*|\s*```$/gi, ''));
  } catch {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'actions');
  }
  if (!Array.isArray(items) || items.length > 100) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'actions');
  }
  for (const [index, item] of items.entries()) {
    const type = item?.name ?? item?.tool_name;
    if (!object(item) || (item.type !== 'action' && item.type !== 'text')) {
      throw new WidgetActionError('INVALID_ACTION_FIELDS', 'type', index + 1);
    }
    if (item.type === 'action' && (!['widget_setState', ...targetedActions].includes(type)
        || Object.hasOwn(item.params ?? item.parameters ?? {}, 'type'))) {
      throw new WidgetActionError('INVALID_ACTION_FIELDS', 'type', index + 1, type);
    }
    if (item.type === 'text' && !text(item.content, 1, Infinity)) {
      throw new WidgetActionError('INVALID_ACTION_FIELDS', 'content', index + 1, 'speech');
    }
  }
  return items;
}

export function checkWidgetActions(data, actions, raw) {
  const items = checkWidgetItems(raw);
  if (!Array.isArray(actions) || items.length !== actions.length) {
    throw new WidgetActionError('INVALID_ACTION_FIELDS', 'actions');
  }
  actions.forEach((action, index) => widgetAction(data, action, index));
}

export function dataOnlyWidget(scene, data) {
  const { id, outlineId, stageId, type, title, order, content, actions } = scene;
  return {
    id, outlineId, stageId, type, title, order,
    content: { type, widgetType: content.widgetType, data },
    actions: actions.map((action, index) => widgetAction(data, action, index)),
  };
}

export const diagramContract = `

EduMind native diagram playback (inline-v1):
Return one complete HTML document with self-contained inline CSS and JS.
Use an SVG diagram, clickable nodes, step-by-step reveal and reset. No imports,
network, navigation, workers, external assets or code execution. Include exactly
one <script type="application/json" id="widget-config"> with the diagram schema
above (type "diagram", nodes, edges, revealOrder). Give every node a matching
id="node-{id}" and use unique simple IDs. Handle teacher messages and clicks
through the same display logic. Show annotation text using textContent.`;

const restricted = new Set([
  'location', 'open', 'fetch', 'XMLHttpRequest', 'WebSocket',
  'Worker', 'SharedWorker', 'eval', 'Function',
]);

function propertyKey(node) {
  if (!node.computed) return node.property.name;
  if (node.property.type === 'Literal') return node.property.value;
  if (node.property.type === 'TemplateLiteral' && !node.property.expressions.length) {
    return node.property.quasis[0].value.cooked;
  }
}

// Follow single-assignment bindings using lexical identity, never the spelling
// of a variable. Unknown receivers and aliases of browser globals stay denied.
function dataReceiver(scopes) {
  const documents = new Set(scopes.globalScope.through
    .filter(ref => ref.identifier.name === 'document').map(ref => ref.identifier));
  const initializers = new Map();
  for (const scope of scopes.scopes) {
    for (const binding of scope.variables) {
      const declaration = binding.defs[0]?.node;
      if (binding.defs.length !== 1 || declaration?.type !== 'VariableDeclarator'
          || declaration.id.type !== 'Identifier' || !declaration.init
          || binding.references.some(ref => ref.isWrite() && !ref.init)) continue;
      for (const ref of binding.references) initializers.set(ref.identifier, declaration.init);
    }
  }
  const queries = new Set(['getElementById', 'querySelector', 'createElement', 'createElementNS']);
  return (receiver, coordinate = false) => {
    const path = [];
    const seen = new Set();
    let node = receiver;
    let rectangle = false;
    while (node && !seen.has(node)) {
      seen.add(node);
      if (node.type === 'Identifier') node = initializers.get(node);
      else if (node.type === 'ChainExpression') node = node.expression;
      else if (node.type === 'MemberExpression') {
        const key = propertyKey(node);
        if (key === undefined) return false;
        path.push(key);
        node = node.object;
      } else if (coordinate && !rectangle && !path.length && node.type === 'CallExpression'
          && node.callee.type === 'MemberExpression' && propertyKey(node.callee) === 'getBoundingClientRect') {
        rectangle = true;
        node = node.callee.object;
      } else if (node.type === 'ObjectExpression') {
        if (rectangle && !path.length) return false;
        if (!path.length) return true;
        const key = path.pop();
        const props = node.properties.filter(p => !p.computed && (p.key?.name ?? p.key?.value) === key);
        if (props.length !== 1 || props[0].kind !== 'init'
            || node.properties.some(p => p.computed || p.type === 'SpreadElement')) return false;
        node = props[0].value;
      } else if (node.type === 'ArrayExpression') {
        if (rectangle && !path.length) return false;
        if (!path.length) return true;
        const index = path.pop();
        if (!Number.isInteger(index) || node.elements.some(e => e?.type === 'SpreadElement')) return false;
        node = node.elements[index];
      } else {
        return !path.length && node.type === 'CallExpression' && node.callee.type === 'MemberExpression'
          && documents.has(node.callee.object) && queries.has(propertyKey(node.callee));
      }
    }
    return false;
  };
}

// Check executable references, including inline handlers. The sandbox and CSP
// still enforce runtime permissions independently of this admission check.
const gameRestricted = new Set([...restricted,
  'parent', 'top', 'opener', 'frames', 'frameElement', 'postMessage', 'defaultView',
  'navigator', 'localStorage', 'sessionStorage', 'indexedDB', 'caches', 'BroadcastChannel',
  'EventSource', 'WebTransport', 'RTCPeerConnection', 'webkitRTCPeerConnection',
  'Audio', 'serviceWorker', 'history', 'navigation', 'cookie', 'innerHTML', 'outerHTML',
  'insertAdjacentHTML', 'setHTML', 'setHTMLUnsafe', 'parseHTMLUnsafe', 'write', 'writeln',
  'href', 'src', 'srcset', 'action', 'formAction', 'setAttributeNS',
  'createContextualFragment', 'DOMParser',
]);
const passiveGameElements = /^(?:div|span|p|button|output|label|input|select|option|ul|ol|li|strong|em|section|article|h[1-6]|canvas|svg|path|g|line|circle|rect|text|polyline|polygon)$/i;
const passiveGameAttributes = /^(?:aria-[a-z-]+|data-[a-z0-9_-]+|class|id|role|draggable|hidden|tabindex|title|type|value|min|max|step|x|y|width|height|cx|cy|r|d|fill|stroke|transform|viewBox)$/;

// A generated stylesheet may only receive literal local CSS and be attached
// to this document. Reject other uses, including passing the node to helpers.
function localStyle(call, scopes, parents) {
  const documents = new Set(scopes.globalScope.through
    .filter(ref => ref.identifier.name === 'document').map(ref => ref.identifier));
  if (!documents.has(call.callee.object) || call.arguments.length !== 1) return false;
  const declaration = parents.get(call);
  if (declaration?.type !== 'VariableDeclarator' || declaration.id.type !== 'Identifier') return false;
  const binding = scopes.getDeclaredVariables(declaration)[0];
  if (!binding || binding.defs.length !== 1) return false;
  let assigned = false;
  let attached = false;
  for (const ref of binding.references) {
    if (ref.init) continue;
    const use = parents.get(ref.identifier);
    const assignment = parents.get(use);
    if (use?.type === 'MemberExpression' && use.object === ref.identifier && propertyKey(use) === 'textContent'
        && assignment?.type === 'AssignmentExpression' && assignment.left === use && assignment.operator === '=') {
      const css = assignment.right;
      const text = css.type === 'Literal' ? css.value
        : css.type === 'TemplateLiteral' && !css.expressions.length ? css.quasis[0].value.cooked : null;
      if (typeof text !== 'string' || /\\|@import|url\s*\(|image-set\s*\(|\/\*/i.test(text)) return false;
      assigned = true;
    } else if (use?.type === 'CallExpression' && use.arguments.length === 1 && use.arguments[0] === ref.identifier
        && use.callee.type === 'MemberExpression' && ['appendChild', 'append'].includes(propertyKey(use.callee))
        && use.callee.object.type === 'MemberExpression' && propertyKey(use.callee.object) === 'head'
        && documents.has(use.callee.object.object) && assignment?.type === 'ExpressionStatement') {
      attached = true;
    } else return false;
  }
  return assigned && attached;
}

export function checkNativeScript(program, game = false, allowedImport) {
  const teachingGame = game === 'game';
  const reject = () => { throw Object.assign(new Error('Unsupported dependency'), { field: 'src' }); };
  const denied = game ? gameRestricted : restricted;
  const scopes = analyze(program, { ecmaVersion: 2024, sourceType: program.sourceType });
  for (const { identifier } of scopes.globalScope.through) {
    if (denied.has(identifier.name)) reject();
  }
  const isData = dataReceiver(scopes);
  const styles = [];
  const parents = new Map();
  const pending = [[program, null]];
  while (pending.length) {
    const [node, parent] = pending.pop();
    if (teachingGame) parents.set(node, parent);
    if (node.type === 'ImportExpression' || (node.type === 'ImportDeclaration' && !allowedImport?.(node)) ||
        (node.type.startsWith('Export') && node.source)) reject();
    if (node.type === 'MemberExpression') {
      const key = propertyKey(node);
      const invoked = parent.callee === node || parent.tag === node || parent.object === node;
      if (denied.has(key) && (invoked || !isData(node.object, teachingGame && key === 'top'))) reject();
      if (allowedImport && typeof key === 'string' && /(?:Loader|loadAsync)$/.test(key)) reject();
      if (game && ['createElement', 'createElementNS', 'setAttribute'].includes(key)) {
        if (parent.callee !== node) reject();
        if (['createElement', 'createElementNS'].includes(key)) {
          const name = parent.arguments[key === 'createElement' ? 0 : 1];
          if (teachingGame && key === 'createElement' && name?.type === 'Literal' && name.value === 'style') {
            styles.push(parent);
          } else if (name?.type !== 'Literal' || typeof name.value !== 'string' || !passiveGameElements.test(name.value)) reject();
        } else {
          const name = parent.arguments[0];
          if (name?.type !== 'Literal' || typeof name.value !== 'string' || !passiveGameAttributes.test(name.value)) reject();
        }
      }
    }
    for (const value of Object.values(node)) {
      if (Array.isArray(value)) {
        for (const child of value) if (child?.type) pending.push([child, node]);
      } else if (value?.type) pending.push([value, node]);
    }
  }
  for (const call of styles) if (!localStyle(call, scopes, parents)) reject();
}

export function nativeDiagram(response, outline) {
  const { html, document, targets, eventHashes } = inspectWidget(response, checkNativeScript);
  const invalid = field => { throw Object.assign(new Error('Invalid native diagram'), { field }); };
  const ids = new Set();
  const stack = [document];
  let svg = false;
  let click = false;
  let message = false;
  while (stack.length) {
    const node = stack.pop();
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    const id = attrs.get('id');
    if (attrs.has('id') && (!id || ids.has(id))) invalid('id');
    if (id) ids.add(id);
    if (['base', 'link', 'frame', 'iframe', 'object', 'embed', 'portal', 'fencedframe', 'form', 'template'].includes(node.tagName)
        || ['src', 'srcset', 'http-equiv'].some(name => attrs.has(name))
        || ['href', 'xlink:href'].some(name => attrs.has(name) && !attrs.get(name).startsWith('#'))) invalid('src');
    const css = node.tagName === 'style' ? node.childNodes.map(child => child.value).join('') : attrs.get('style');
    if (css && /@import|url\(\s*(?!['"]?#)/i.test(css)) invalid('src');
    if (node.tagName === 'svg') svg = true;
    if (attrs.get('onclick')?.trim()) click = true;
    if (node.tagName === 'script' && id !== 'widget-config') {
      if (attrs.has('nomodule') || !['', 'module', 'text/javascript', 'application/javascript']
        .includes(attrs.get('type') ?? '')) invalid('html');
      const code = node.childNodes.map(child => child.value).join('');
      if (/\.onclick\s*=|addEventListener\s*\(\s*['"]click['"]/.test(code)) click = true;
      if (/\bonmessage\s*=|addEventListener\s*\(\s*['"]message['"]/.test(code)) message = true;
    }
    stack.push(...node.childNodes ?? []);
  }
  if (!svg || !click || !message) invalid('html');
  const config = readConfig(document);
  if (!object(config) || Object.keys(config).some(key => !['type', 'nodes', 'edges', 'revealOrder'].includes(key))) invalid('data');
  const diagram = diagramData({ type: 'diagram', ...config }, outline.widgetOutline);
  if (diagram && (config.nodes.some(n => Object.keys(n).some(k => !['id', 'label', 'icon', 'details'].includes(k)))
      || config.edges.some(e => Object.keys(e).some(k => !['from', 'to', 'label'].includes(k))))) invalid('data');
  if (!diagram || diagram.nodes.some(node => !targets.includes('node-' + node.id))) invalid('data');
  const { nodes, edges, revealOrder } = diagram;
  return {
    kind: 'widget_html', version: 1, html, sha256: createHash('sha256').update(html).digest('hex'),
    config: { type: 'diagram', nodes, edges, revealOrder }, targets, eventHashes,
    assetSet: 'inline-v1', messageProfile: 'diagram-v1',
  };
}
