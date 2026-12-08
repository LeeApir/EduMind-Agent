import { createHash } from 'node:crypto';
import { parse, serialize } from 'parse5';

export const simulationContract = `

## EduMind simulation playback contract

EduMind plays the HTML in a separate sandbox using only the document's own
inline styles and scripts. Keep it self-contained. Use Canvas/SVG and ordinary
DOM event listeners without remote resources, imports, network APIs, storage,
or generated code execution (such as eval or Function).
Keep the original widget-config schema and allow the student controls to work
independently of teacher messages. Use simple unique IDs for teacher targets.
`;

export class SimulationOutputError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

const identifier = value => typeof value === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(value);
const arrayOf = (value, low, high) => Array.isArray(value) && value.length >= low && value.length <= high;
const text = (value, low, high) => typeof value === 'string' && value.trim().length >= low && value.length <= high;
const numeric = value => Number.isFinite(value) && Math.abs(value) <= 1000000;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function readConfig(document) {
  const stack = [document];
  let script;
  while (stack.length) {
    const node = stack.pop();
    if (node.tagName === 'script'
        && node.attrs.some(({ name, value }) => name === 'id' && value === 'widget-config')) {
      if (script || !node.attrs.some(({ name, value }) =>
        name === 'type' && value.trim().toLowerCase() === 'application/json')) {
        throw new SimulationOutputError('SIMULATION_CONFIG_INVALID');
      }
      script = node;
    }
    for (const child of node.childNodes ?? []) stack.push(child);
  }
  if (!script) return undefined;
  try {
    return JSON.parse(script.childNodes.map(node => node.value).join(''));
  } catch {
    throw new SimulationOutputError('SIMULATION_CONFIG_INVALID');
  }
}

export function supportedSimulationValue(variable, value) {
  if (!variable) return false;
  if (variable.options) return variable.options.some(option => option.value === value);
  return numeric(value) && value >= variable.min && value <= variable.max;
}

function readVariable(variable) {
  if (!object(variable) || !identifier(variable.name) || !text(variable.label, 1, 100)) return null;
  const { name, label, min, max, default: initial, unit = '', options } = variable;
  if (options === undefined) {
    const range = { name, label, min, max, default: initial, unit };
    return numeric(min) && numeric(max) && min < max && supportedSimulationValue(range, initial)
      && text(unit, 0, 24) ? range : null;
  }
  if (!arrayOf(options, 2, 8) || options.some(item => !object(item)
    || !identifier(item.value) || !text(item.label, 1, 100))) return null;
  const choice = { name, label, default: initial, options: options.map(({ value, label }) => ({ value, label })) };
  return new Set(options.map(option => option.value)).size === options.length
    && supportedSimulationValue(choice, initial) ? choice : null;
}

function readComparison(comparison, variables) {
  const { label, unit, note, input, choice, rates } = comparison ?? {};
  const inputVariable = variables.get(input);
  const choiceVariable = variables.get(choice);
  if (!text(label, 1, 100) || !text(unit, 0, 24) || !text(note, 1, 1000)
      || !inputVariable || inputVariable.options || inputVariable.min < 0 || !choiceVariable?.options
      || !arrayOf(rates, choiceVariable.options.length, choiceVariable.options.length)
      || rates.some(value => !numeric(value) || value < 0)) {
    throw new SimulationOutputError('SIMULATION_COMPARISON_INVALID');
  }
  return { label, unit, note, input, choice, rates };
}

function readSimulationConfig(document) {
  const config = readConfig(document);
  if (config === undefined) return [];
  if (config?.type !== 'simulation' || !text(config.concept, 1, 256) || !text(config.description ?? '', 0, 1000)) {
    throw new SimulationOutputError('SIMULATION_CONFIG_INVALID');
  }
  if (!arrayOf(config.variables, 1, 8)) throw new SimulationOutputError('SIMULATION_VARIABLE_INVALID');
  const variables = new Map();
  for (const raw of config.variables) {
    const variable = readVariable(raw);
    if (!variable || variables.has(variable.name)) throw new SimulationOutputError('SIMULATION_VARIABLE_INVALID');
    variables.set(variable.name, variable);
  }
  if (!arrayOf(config.presets ?? [], 0, 8)) throw new SimulationOutputError('SIMULATION_PRESET_INVALID');
  for (const preset of config.presets ?? []) {
    if (!text(preset?.name, 1, 100) || !object(preset.variables)) {
      throw new SimulationOutputError('SIMULATION_PRESET_INVALID');
    }
    const entries = Object.entries(preset.variables);
    if (!entries.length || entries.some(([name, value]) => !supportedSimulationValue(variables.get(name), value))) {
      throw new SimulationOutputError('SIMULATION_PRESET_INVALID');
    }
  }
  if (Object.hasOwn(config, 'comparison')) readComparison(config.comparison, variables);
  return [...variables.values()];
}

export function readSimulationResponse(response) {
  const html = response.match(/^\s*```(?:html)?[^\S\r\n]*\r?\n([\s\S]*?)\r?\n```\s*$/i)?.[1] ?? response;
  const document = parse(html, { sourceCodeLocationInfo: true });
  const root = document.childNodes.find(node => node.tagName === 'html');
  const hasDocument = root?.sourceCodeLocation?.startTag
    || document.childNodes.some(node => node.nodeName === '#documentType');
  if (!hasDocument || !root?.childNodes.some(node => node.tagName === 'body' && node.sourceCodeLocation?.endTag)) {
    throw new SimulationOutputError('SIMULATION_HTML_INVALID');
  }
  const targets = new Set();
  const eventHashes = new Set();
  let interactiveScript = false;
  const stack = [root];
  while (stack.length) {
    const node = stack.pop();
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    if (node.tagName === 'script' && !attrs.has('src')
        && /^(?:|module|text\/javascript|application\/javascript)$/i.test(attrs.get('type')?.trim() ?? '')
        && node.childNodes.some(child => child.value?.trim())) interactiveScript = true;
    const id = attrs.get('id');
    if (id && !['meta', 'script', 'style', 'link'].includes(node.tagName)
        && /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(id)) targets.add(id);
    for (const [name, value] of attrs) {
      if (/^on[a-z]+$/.test(name)) eventHashes.add(createHash('sha256').update(value).digest('base64'));
    }
    for (const child of node.childNodes ?? []) stack.push(child);
  }
  if (!interactiveScript || targets.size > 256 || eventHashes.size > 128) {
    throw new SimulationOutputError('SIMULATION_HTML_INVALID');
  }
  return {
    inputHtml: serialize(document),
    data: { kind: 'simulation_html', html, targets: [...targets], eventHashes: [...eventHashes],
      variables: readSimulationConfig(document) },
  };
}
