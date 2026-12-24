import { parse } from 'acorn';
import type { DefaultTreeAdapterTypes } from 'parse5';

export type ThreeBundle = typeof import('virtual:edumind-three-runtime').default;
const paths = {
  three: '/vendor/interactive/three@0.160.0/build/three.module.js',
  'three/addons/': '/vendor/interactive/three@0.160.0/examples/jsm/',
};

export function inlineModule(node: DefaultTreeAdapterTypes.Element) {
  const text = node.childNodes.map(child => 'value' in child ? child.value : '').join('');
  const program = parse(text, { ecmaVersion: 'latest', sourceType: 'module' });
  let result = text;
  for (const item of [...program.body].reverse()) {
    if (item.type !== 'ImportDeclaration') continue;
    const [binding] = item.specifiers;
    if (!binding || item.specifiers.length !== 1) throw new Error('Unsupported 3D module');
    const name = binding.local.name;
    const value = item.source.value === 'three' && binding.type === 'ImportNamespaceSpecifier'
      ? 'library'
      : item.source.value === 'three/addons/controls/OrbitControls.js'
        && binding.type === 'ImportSpecifier' && 'name' in binding.imported
        && binding.imported.name === 'OrbitControls' ? 'Controls' : '';
    if (!value) throw new Error('Unsupported 3D module');
    result = result.slice(0, item.start) + `const ${name} = __edumindThree.${value};` + result.slice(item.end);
  }
  return result;
}

export function checkImportMap(node: DefaultTreeAdapterTypes.Element) {
  const text = node.childNodes.map(child => 'value' in child ? child.value : '').join('');
  const map = JSON.parse(text);
  if (!map.imports || Object.keys(map).length !== 1 || Object.keys(map.imports).length !== 2
    || Object.entries(paths).some(([key, value]) => map.imports[key] !== value)) throw new Error('Unsupported 3D importmap');
}
