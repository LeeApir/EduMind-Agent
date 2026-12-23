import { buildSync } from 'esbuild';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

export function threeRuntime(): Plugin {
  const virtual = 'virtual:edumind-three-runtime';
  const resolved = '\0' + virtual;
  return {
    name: 'edumind-three-runtime',
    resolveId(id) { if (id === virtual) return resolved; },
    load(id) {
      if (id !== resolved) return;
      const bundle = buildSync({
        entryPoints: [fileURLToPath(new URL('./src/three-runtime/runtime.js', import.meta.url))],
        bundle: true, write: false, minify: true, format: 'iife', globalName: '__edumindThree',
        legalComments: 'inline', platform: 'browser', target: 'es2020',
      }).outputFiles[0].text;
      if (/<\/script/i.test(bundle)) throw new Error('Unsafe inline Three.js bundle');
      const sha256 = createHash('sha256').update(bundle).digest('hex');
      return 'export default ' + JSON.stringify({ assetSet: 'three-0.160.0-inline-v1', sha256, source: bundle });
    },
  };
}
