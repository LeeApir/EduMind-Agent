import { createHash } from 'node:crypto';
import { inspectWidget, readConfig } from './simulation.mjs';
import { checkNativeScript } from './widgets.mjs';

export const gameContentContract = `

EduMind native game playback (inline-v1):
Use the original game widget-config and retain the gameType from the outline.
Return a complete self-contained HTML document with an objective, meaningful
player controls, feedback, an attainable success condition and a reset control.
Keep all progress and scores in memory. This overrides the storage requests
above. Do not use external assets, imports, uploads, network or navigation,
browser storage, workers, cross-frame calls, or generated code execution.
Use inline CSS and ordinary DOM operations. Use simple unique IDs for teacher
targets. Handle highlight, annotation and reveal messages as presentation only.
Teacher messages must not start, reset, score or otherwise play the game.
`;
export const gameActionContract = '\nUse only the listed #IDs for highlight, annotation or reveal. '
  + 'Explain the objective, controls and feedback using speech. Do not send widget_setState or play the game for the student.';

const object = value => value && typeof value === 'object' && !Array.isArray(value);
const text = (value, max) => typeof value === 'string' && value.length <= max && Boolean(value.trim());
const identifier = value => typeof value === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(value);
const keysAre = (value, keys) => object(value) && Object.keys(value).every(key => keys.includes(key));

export const gameTypes = ['action', 'puzzle', 'strategy', 'card'];

export function supportsGame(outline) {
  return gameTypes.includes(outline.widgetOutline?.gameType) && text(outline.widgetOutline?.challenge, 2000);
}

function invalid(field) {
  throw Object.assign(new Error('Invalid native game'), { field });
}

function checkConfig(config, outline) {
  if (!keysAre(config, ['type', 'gameType', 'description', 'gameConfig', 'scoring', 'achievements'])
      || config.type !== 'game' || config.gameType !== outline.widgetOutline.gameType
      || !text(config.description, 2000)) invalid('data');
  const { gameConfig, scoring, achievements } = config;
  if (!keysAre(gameConfig, ['controls', 'targets', 'initialConditions', 'successCondition', 'levels'])
      || !Array.isArray(gameConfig.controls) || gameConfig.controls.length < 1 || gameConfig.controls.length > 32
      || !gameConfig.controls.every(control => text(control, 100))
      || new Set(gameConfig.controls).size !== gameConfig.controls.length
      || !text(gameConfig.successCondition, 1000)
      || (gameConfig.targets !== undefined && !Array.isArray(gameConfig.targets))
      || (gameConfig.initialConditions !== undefined && !object(gameConfig.initialConditions))
      || (gameConfig.levels !== undefined && !Array.isArray(gameConfig.levels))) invalid('data');
  if (scoring !== undefined && (!keysAre(scoring, ['completionPoints', 'accuracyBonus', 'timeBonus'])
      || (scoring.completionPoints !== undefined && (!Number.isFinite(scoring.completionPoints)
        || scoring.completionPoints < 0 || scoring.completionPoints > 1000000))
      || (scoring.accuracyBonus !== undefined && !text(scoring.accuracyBonus, 1000))
      || (scoring.timeBonus !== undefined && typeof scoring.timeBonus !== 'boolean'))) invalid('data');
  if (achievements !== undefined && (!Array.isArray(achievements) || achievements.length > 24
      || achievements.some(item => !keysAre(item, ['id', 'name', 'description', 'icon'])
        || !identifier(item.id) || !text(item.name, 100) || !text(item.description, 500)
        || (item.icon !== undefined && !text(item.icon, 32)))
      || new Set(achievements.map(item => item.id)).size !== achievements.length)) invalid('data');

  const pending = [[config, 0]];
  for (const [value, depth] of pending) {
    if (pending.length > 1024 || depth > 8 || (typeof value === 'number' && !Number.isFinite(value))
        || (typeof value === 'string' && value.length > 2000)) invalid('data');
    if (value && typeof value === 'object') {
      if (Object.keys(value).some(key => ['__proto__', 'prototype', 'constructor'].includes(key))) invalid('data');
      for (const item of Object.values(value)) pending.push([item, depth + 1]);
    }
  }
  if (Buffer.byteLength(JSON.stringify(config)) > 32768) invalid('data');
}

export function inspectNativeDocument(response, checkScript, moduleCheck) {
  const inspected = inspectWidget(response, checkScript, Boolean(moduleCheck));
  const { document, targets } = inspected;
  const ids = new Set();
  const stack = [document];
  let input = false;
  let messages = false;
  for (const node of stack) {
    stack.push(...node.childNodes ?? []);
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    const id = attrs.get('id');
    if (attrs.has('id') && (!id || ids.has(id))) invalid('id');
    if (id) ids.add(id);
    if (['a', 'area', 'base', 'link', 'frame', 'iframe', 'object', 'embed', 'portal', 'fencedframe',
      'form', 'template', 'audio', 'video', 'source', 'track'].includes(node.tagName)
        || ['src', 'srcset', 'http-equiv', 'action', 'formaction', 'ping'].some(name => attrs.has(name))
        || ['href', 'xlink:href'].some(name => attrs.has(name) && !attrs.get(name).startsWith('#'))) invalid('src');
    const css = node.tagName === 'style' ? node.childNodes.map(child => child.value).join('') : attrs.get('style');
    if (css && /@import|url\(\s*(?!['"]?#)/i.test(css)) invalid('src');
    if ([...attrs].some(([key, value]) => /^on(click|input|change|key\w+|pointer\w+|touch\w+|drag\w+|drop)$/.test(key)
        && value.trim())) input = true;
    if (node.tagName === 'script' && id !== 'widget-config') {
      if (moduleCheck && ['importmap', 'module'].includes(attrs.get('type'))) {
        moduleCheck(node);
        if (attrs.get('type') === 'importmap') continue;
      } else if (attrs.has('nomodule') || !['', 'text/javascript', 'application/javascript']
        .includes(attrs.get('type') ?? '')) invalid('html');
      const code = node.childNodes.map(child => child.value).join('');
      if (/\.on(?:click|input|change|key\w+|pointer\w+|touch\w+|drag\w+|drop)\s*=|addEventListener\s*\(\s*['"](?:click|input|change|key\w+|pointer\w+|touch\w+|drag\w+|drop)['"]/.test(code)) input = true;
      if (/\bonmessage\s*=|addEventListener\s*\(\s*['"]message['"]/.test(code)) messages = true;
    }
  }
  if (!input || !messages || !targets.length) invalid('html');
  return inspected;
}

export function nativeGame(response, outline) {
  const { html, document, targets, eventHashes } = inspectNativeDocument(response, program => checkNativeScript(program, 'game'));
  const config = readConfig(document);
  checkConfig(config, outline);
  return {
    kind: 'widget_html', version: 1, html, sha256: createHash('sha256').update(html).digest('hex'),
    config, targets, eventHashes, assetSet: 'inline-v1', messageProfile: 'game-v1',
  };
}
