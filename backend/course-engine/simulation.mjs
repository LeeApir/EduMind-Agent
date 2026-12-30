import { createHash } from 'node:crypto';
import { parse as parseJavaScript } from 'acorn';
import { html as htmlSyntax, parse } from 'parse5';

export const simulationContract = `

## EduMind simulation playback contract

EduMind plays the HTML in a separate sandbox using only the document's own
inline styles and scripts. Keep it self-contained. Use Canvas/SVG and ordinary
DOM event listeners without remote resources, imports, network APIs, storage,
or generated code execution (such as eval or Function).
Allow the student controls to work independently of teacher messages. If you
include widget-config for teacher-controlled state, use the original schema
with 1–8 unique ASCII variable names and in-range defaults. You can omit
widget-config when the document handles all student controls itself.
Use simple unique IDs for teacher targets.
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

export function readConfig(document, { uniqueKeys = false } = {}) {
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
    const source = script.childNodes.map(node => node.value).join('');
    const config = JSON.parse(source);
    if (uniqueKeys) {
      const tree = parseJavaScript('(' + source + '\n)', { ecmaVersion: 'latest' });
      const stack = [tree.body[0].expression];
      while (stack.length) {
        const node = stack.pop();
        if (node.type === 'ObjectExpression') {
          const keys = node.properties.map(property => property.key.value);
          if (new Set(keys).size !== keys.length) throw new Error('Duplicate config keys');
          stack.push(...node.properties.map(property => property.value));
        } else if (node.type === 'ArrayExpression') {
          stack.push(...node.elements);
        }
      }
    }
    return config;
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

const classicScriptType = /^(?:|(?:application|text)\/(?:java|ecma)script)$/;
const browserScriptAlias = /^(?:(?:application|text)\/x-(?:java|ecma)script|text\/(?:javascript1\.[0-5]|jscript|livescript))$/;

export function inspectWidget(response, checkScript, allowImports = false, checkDocument) {
  const wrapped = !response.trimStart().startsWith('<')
    && response.match(/^[\t ]*```(?:html)?[\t ]*\r?\n([\s\S]*?)\r?\n[\t ]*```[\t ]*$/im);
  const html = wrapped ? wrapped[1] : response;
  let incomplete = false;
  const document = parse(html, {
    sourceCodeLocationInfo: true,
    onParseError: ({ code }) => { if (code.startsWith('eof-')) incomplete = true; },
  });
  const root = document.childNodes.find(node => node.tagName === 'html');
  checkDocument?.(document);
  if (incomplete && !checkDocument) throw new SimulationOutputError('SIMULATION_HTML_INCOMPLETE');
  let hasMarkup = false;
  const targets = new Set();
  const eventHashes = new Set();
  const scripts = [];
  const stack = [...(root ? [root] : [])];
  while (stack.length) {
    const node = stack.pop();
    if (node.sourceCodeLocation?.startTag) hasMarkup = true;
    if (['base', 'link', 'frame', 'iframe', 'object', 'embed', 'portal', 'fencedframe'].includes(node.tagName)) continue;
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    if (node.tagName === 'script' && node.namespaceURI === htmlSyntax.NS.HTML && !attrs.has('src')) {
      const type = attrs.get('type')?.trim().toLowerCase() ?? '';
      // A stricter admission check should still inspect browser-executable scripts
      // whose aliases or nomodule attribute the widget contract rejects.
      const classic = checkDocument
        ? classicScriptType.test(type) || browserScriptAlias.test(type)
        : !attrs.has('nomodule') && classicScriptType.test(type);
      if (type === 'module' || classic) {
        const source = node.childNodes.map(child => child.value ?? '').join('');
        if (source.trim()) scripts.push([source, type === 'module' ? 'module' : 'script']);
      }
    }
    const id = attrs.get('id');
    if (id && !['meta', 'script', 'style', 'link'].includes(node.tagName)
        && /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(id)) targets.add(id);
    for (const [name, value] of attrs) {
      if (/^on[a-z]+$/.test(name) && value.trim()) {
        eventHashes.add(createHash('sha256').update(value).digest('base64'));
        scripts.push([`function handler(event) {\n${value}\n}`, 'script']);
      }
    }
    for (const child of node.childNodes ?? []) stack.push(child);
  }
  if (!checkDocument) {
    if (!hasMarkup) throw new SimulationOutputError('SIMULATION_HTML_INCOMPLETE');
    if (!scripts.length) throw new SimulationOutputError('SIMULATION_INLINE_SCRIPT_MISSING');
  }
  if (targets.size > 256 || eventHashes.size > 128) {
    throw new SimulationOutputError('SIMULATION_HTML_LIMIT_EXCEEDED');
  }
  let syntaxError = false;
  for (const [source, sourceType] of scripts) {
    let parsed;
    try {
      parsed = parseJavaScript(source, { ecmaVersion: 'latest', sourceType, ranges: Boolean(checkScript) });
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      if (!checkDocument) throw new SimulationOutputError('SIMULATION_JS_SYNTAX_ERROR');
      // Check the other scripts before reporting a repairable document error.
      syntaxError = true;
      continue;
    }
    checkScript?.(parsed);
    if (!allowImports && sourceType === 'module' && parsed.body.some(statement => statement.source)) {
      throw new SimulationOutputError('SIMULATION_SCRIPT_IMPORT_UNSUPPORTED');
    }
  }
  if (incomplete || !hasMarkup) throw new SimulationOutputError('SIMULATION_HTML_INCOMPLETE');
  if (!scripts.length) throw new SimulationOutputError('SIMULATION_INLINE_SCRIPT_MISSING');
  if (syntaxError) throw new SimulationOutputError('SIMULATION_JS_SYNTAX_ERROR');
  return { document, html, targets: [...targets], eventHashes: [...eventHashes] };
}

export function readSimulationResponse(response) {
  const { document, ...source } = inspectWidget(response);
  const authored = { kind: 'simulation_html', ...source };
  try {
    return { ...authored, variables: readSimulationConfig(document) };
  } catch (error) {
    // Metadata guides teacher messages. It must not block the HTML's own controls.
    if (!(error instanceof SimulationOutputError)) throw error;
    return { ...authored, variables: [], teacherConfigWarning: error.code };
  }
}
