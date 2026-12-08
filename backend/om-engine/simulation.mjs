import { parse } from 'parse5';

export const simulationContract = `

## EduMind simulation playback contract

Keep the HTML response and embed one application/json script with id="widget-config".
EduMind renders the config as a native control panel. Use JSON data for all controls
and comparison results, including any behavior also shown by the HTML. Do not
rely on custom scripts, graphics or external assets for the learning task.

Use type "simulation", concept, description, variables and optional presets.
Declare 1–8 variables. Use unique ASCII names (letters first, then letters,
digits, underscore or hyphen, up to 40 characters as for option values).
For a slider use name, label, min, max, default and optional unit. Use finite
numbers from -1000000 to 1000000, min < max, and a default in range.
For a choice use name, label, options (2–8 objects with value and label)
and default (one of those values). Use this for modes like process versus thread.
Presets use name and variables; set only declared variables to in-range numbers
or declared option values. Use at most eight presets.

For a quantitative mode comparison include "comparison" with label, unit, note,
input (the name of one non-negative slider), choice (the name of one choice
variable), and rates (one non-negative numeric rate per option, in option order).
The panel shows slider value × rate for each option and marks the selected one.
The rates must be illustrative, with assumptions explained in note. Do not
present invented values as benchmarks. Keep labels at most 100 characters,
units at most 24, concept at most 256, and description and note at most 1000.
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

function readConfig(html) {
  const stack = [parse(html)];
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
  if (!script) throw new SimulationOutputError('SIMULATION_CONFIG_MISSING');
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

export function readSimulationResponse(html) {
  const config = readConfig(html);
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
  const presets = (config.presets ?? []).map(preset => {
    if (!text(preset?.name, 1, 100) || !object(preset.variables)) {
      throw new SimulationOutputError('SIMULATION_PRESET_INVALID');
    }
    const entries = Object.entries(preset.variables);
    if (!entries.length || entries.some(([name, value]) => !supportedSimulationValue(variables.get(name), value))) {
      throw new SimulationOutputError('SIMULATION_PRESET_INVALID');
    }
    return { name: preset.name, variables: Object.fromEntries(entries) };
  });
  const data = {
    kind: 'simulation', concept: config.concept, description: config.description ?? '',
    variables: [...variables.values()], presets,
  };
  if (Object.hasOwn(config, 'comparison')) data.comparison = readComparison(config.comparison, variables);
  return data;
}
