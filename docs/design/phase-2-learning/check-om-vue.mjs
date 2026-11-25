// Design spike. Run with Node 22.18+ and the local OpenMAIC checkout.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';

const upstream = process.argv[2];
assert.ok(upstream, 'Pass the path to the OpenMAIC checkout.');
const revision = '959909c5e20f22c85b759312b29d53135a0c59c6';
const source = 'lib/standalone-player/playback/pause-gate.ts';
const path = resolve(upstream, source);
assert.deepEqual(readFileSync(path), execFileSync('git', ['-C', upstream, 'show', revision + ':' + source]));
const { PauseGate, pausableDelay } = await import(pathToFileURL(path).href);
const requireWeb = createRequire(new URL('../../../web/package.json', import.meta.url));
const { effectScope, ref, onScopeDispose, watch } = requireWeb('vue');
const { frames } = JSON.parse(readFileSync(new URL('../../acceptance/phase-1.5-binary-search-program-frames-t130/browser-verification.json', import.meta.url)));

const scope = effectScope();
const paused = ref(true);
const frame = ref(frames[1]);
const gate = new PauseGate();
const controller = new AbortController();
scope.run(() => {
  watch(paused, value => gate.set(value), { immediate: true, flush: 'sync' });
  onScopeDispose(() => controller.abort());
});
async function advance(next) {
  await pausableDelay(5, { signal: controller.signal, gate });
  if (!controller.signal.aborted) frame.value = next;
}
const step = advance(frames[2]);
await delay(20);
assert.equal(frame.value.frame_id, 'f1');
paused.value = false;
await step;
assert.deepEqual([frame.value.frame_id, frame.value.right, frame.value.mid, frame.value.line], ['f2', 1, 2, 13]);
const pending = advance(frames[3]);
scope.stop();
await pending;
assert.equal(frame.value.frame_id, 'f2');
console.log('PASS: Vue scope controls upstream pause, resume and cancellation at T131 f2.');
