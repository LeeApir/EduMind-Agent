import { createHash } from 'node:crypto';
import { inspectNativeDocument } from './native-game.mjs';
import { checkNativeScript } from './widgets.mjs';
import { readConfig } from './simulation.mjs';

export const skillContract = `

EduMind procedural practice (inline-v1):
Keep the original widget-config, task, ordered steps, tools, success criteria
and error consequences from the outline. Use actual visible controls with
stable IDs (step IDs suffixed by -control), feedback-panel, state-panel,
progress-display, success-criteria and reset-btn. Give the learner a meaningful
choice or measurement; incorrect operations must change the visible state and
require correction. Completion depends on the task conditions. All progress
is temporary. No network, browser storage, external resources, cross-frame
calls, generated code execution or imports. The teacher may highlight,
annotate and reveal actual #IDs, but may not set completedSteps or alter
learner progress. Keep the original HTML and inline scripts.
`;
export const skillActionContract = '\nUse only listed #IDs for highlight, annotation and reveal. Explain choices and consequences. Do not issue widget_setState or operate the task for the student.';

const object = value => value && typeof value === 'object' && !Array.isArray(value);
const text = (value, max = 1000) => typeof value === 'string' && value.length <= max && Boolean(value.trim());
const identifier = value => typeof value === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(value);
const strings = (value, empty = false) => Array.isArray(value) && value.length <= 24
  && (empty || value.length > 0) && value.every(item => text(item)) && new Set(value).size === value.length;
const fields = (value, names) => object(value) && Object.keys(value).every(key => names.includes(key));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const types = ['repair', 'assembly', 'inspection', 'operation', 'custom'];

export function supportsSkill(outline) {
  const o = outline.widgetOutline;
  return object(o) && types.includes(o.procedureType) && text(o.task)
    && strings(o.tools, true) && strings(o.steps) && strings(o.successCriteria) && strings(o.errorConsequences);
}
function invalid(field) { throw Object.assign(new Error('Invalid procedural practice'), { field }); }

export function nativeSkill(response, outline) {
  const { html, document, targets, eventHashes } = inspectNativeDocument(response, program => checkNativeScript(program, true));
  const config = readConfig(document);
  const plan = outline.widgetOutline;
  if (!fields(config, ['type', 'task', 'description', 'tools', 'steps', 'successCriteria', 'errorConsequences'])
      || config.type !== 'procedural-skill' || config.task !== plan.task || !text(config.description, 2000)
      || !same(config.tools, plan.tools) || !same(config.successCriteria, plan.successCriteria)
      || !same(config.errorConsequences, plan.errorConsequences)
      || !Array.isArray(config.steps) || config.steps.length !== plan.steps.length
      || !config.steps.every((step, index) => fields(step, ['id', 'title', 'description', 'tools', 'successCriteria'])
        && identifier(step.id) && text(step.title) && text(step.description)
        && [step.title, step.description].includes(plan.steps[index])
        && strings(step.tools, true) && step.tools.every(tool => plan.tools.includes(tool))
        && strings(step.successCriteria))
      || new Set(config.steps.map(step => step.id)).size !== config.steps.length
      || Buffer.byteLength(JSON.stringify(config)) > 32768) invalid('data');

  const nodes = new Map();
  const pending = [document];
  for (const node of pending) {
    pending.push(...node.childNodes ?? []);
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    if (attrs.has('id')) nodes.set(attrs.get('id'), { node, attrs });
  }
  function control(id) {
    const item = nodes.get(id);
    if (!item || item.attrs.has('hidden') || item.attrs.has('disabled')
        || /display\s*:\s*none|visibility\s*:\s*hidden/i.test(item.attrs.get('style') ?? '')) return false;
    const { node, attrs } = item;
    if (node.tagName === 'input') return attrs.get('type') !== 'hidden';
    if (node.tagName === 'select') return node.childNodes.some(child => child.tagName === 'option');
    return node.tagName === 'button' && node.childNodes.some(child => child.value?.trim() || child.tagName);
  }
  const decisions = [...nodes].filter(([id]) => control(id) && id !== 'reset-btn');
  const meaningfulInput = decisions.some(([, item]) =>
    item.node.tagName === 'select' && item.node.childNodes.filter(child => child.tagName === 'option').length >= 2
    || item.node.tagName === 'input' && ['text', 'number', 'range', 'radio'].includes(item.attrs.get('type') ?? 'text'));
  const extraChoices = decisions.filter(([id, item]) => item.node.tagName === 'button'
    && !config.steps.some(step => id === step.id + '-control'));
  if (!['feedback-panel', 'state-panel', 'progress-display', 'success-criteria'].every(id => targets.includes(id))
      || !control('reset-btn') || !config.steps.every(step => control(step.id + '-control'))
      || (!meaningfulInput && extraChoices.length < 2)) invalid('html');
  return { kind: 'widget_html', version: 1, html, sha256: createHash('sha256').update(html).digest('hex'),
    config, targets, eventHashes, assetSet: 'inline-v1', messageProfile: 'skill-v1' };
}
