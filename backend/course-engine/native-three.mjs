import { createHash } from 'node:crypto';
import { inspectNativeDocument } from './native-game.mjs';
import { checkNativeScript } from './widgets.mjs';
import { readConfig } from './simulation.mjs';

export const threeAssetSet = 'three-0.160.0-inline-v1';
const modulePath = '/vendor/interactive/three@0.160.0/';
const imports = { three: modulePath + 'build/three.module.js', 'three/addons/': modulePath + 'examples/jsm/' };
export const threeContract = `

EduMind supports the exact importmap paths in this template and only imports
from "three" and "three/addons/controls/OrbitControls.js". Use a namespace
import for THREE and the named OrbitControls import. Use procedural materials,
inline canvas textures and native controls. No other modules, external assets,
network, storage, navigation, generated code execution or cross-frame calls.
Use real WebGLRenderer and OrbitControls; handle context failure explicitly.
Retain the original widget-config type and visualizationType. Teacher actions
may highlight, annotate or reveal existing DOM elements, without mutating
simulation state. Use unique simple IDs for their targets.
`;
export const threeActionContract = '\nUse only listed #IDs for highlight, annotation and reveal. Explain the visualization and student controls; no widget_setState.';
const object = value => value && typeof value === 'object' && !Array.isArray(value);
const text = (value, max) => typeof value === 'string' && value.length <= max && Boolean(value.trim());
const id = value => typeof value === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(value);
const fields = (value, names) => object(value) && Object.keys(value).every(key => names.includes(key));
export function supportsThree(outline) {
  return id(outline.widgetOutline?.visualizationType);
}
function invalid(field) { throw Object.assign(new Error('Invalid 3D visualization'), { field }); }

function allowedImport(node) {
  return node.source.value === 'three' && node.specifiers.length === 1
    && node.specifiers[0].type === 'ImportNamespaceSpecifier'
    || node.source.value === 'three/addons/controls/OrbitControls.js' && node.specifiers.length === 1
    && node.specifiers[0].type === 'ImportSpecifier' && node.specifiers[0].imported.name === 'OrbitControls';
}
export function nativeThree(response, outline) {
  let mapCount = 0;
  const modules = new Set();
  const inspected = inspectNativeDocument(response, program => {
    checkNativeScript(program, true, allowedImport);
    for (const node of program.body) {
      if (node.type === 'ImportDeclaration') modules.add(node.source.value);
      if (node.type.startsWith('Export')) invalid('src');
    }
  }, node => {
    if (node.attrs.find(attr => attr.name === 'type')?.value !== 'importmap') return;
    mapCount++;
    let map;
    try { map = JSON.parse(node.childNodes.map(child => child.value).join('')); } catch { invalid('src'); }
    if (!fields(map, ['imports']) || !fields(map.imports, Object.keys(imports))
        || Object.entries(imports).some(([key, value]) => map.imports[key] !== value)) invalid('src');
  });
  if (mapCount !== 1 || modules.size !== 2) invalid('src');
  const { html, document, targets, eventHashes } = inspected;
  const config = readConfig(document);
  if (!fields(config, ['type', 'visualizationType', 'description', 'objects', 'interactions', 'presets'])
      || config.type !== 'visualization3d' || config.visualizationType !== outline.widgetOutline.visualizationType
      || !text(config.description, 2000) || !Array.isArray(config.objects) || !config.objects.length
      || config.objects.length > 64 || !config.objects.every(item => fields(item, ['id', 'type', 'material', 'position', 'scale', 'label'])
        && id(item.id) && text(item.type, 100))
      || new Set(config.objects.map(item => item.id)).size !== config.objects.length
      || !Array.isArray(config.interactions) || !config.interactions.length || config.interactions.length > 32
      || !config.interactions.every(item => fields(item, ['type', 'target', 'param', 'min', 'max', 'default', 'action', 'label'])
        && text(item.type, 40))
      || (config.presets !== undefined && (!Array.isArray(config.presets) || config.presets.length > 16
        || !config.presets.every(item => fields(item, ['name', 'state']) && text(item.name, 100) && object(item.state))))) invalid('data');
  if (Buffer.byteLength(JSON.stringify(config)) > 32768) invalid('data');
  return { kind: 'widget_html', version: 1, html, sha256: createHash('sha256').update(html).digest('hex'),
    config, targets, eventHashes, assetSet: threeAssetSet, messageProfile: 'three-v1' };
}
