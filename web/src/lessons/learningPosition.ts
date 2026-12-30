import { onBeforeUnmount, watch } from 'vue';
import { readSession } from '../api/auth';

type Kind = 'classroom' | 'handout';
type Observation =
  | { action: 'scene_playback'; locator: { kind: 'classroom'; scene: string } }
  | { action: 'chapter_selected' | 'read_anchor'; locator: { kind: 'handout'; anchor: string } };

interface Scope { owner: string; course: string }
interface Position {
  course_id: string;
  course_version: string;
  lease: string;
  position_revision: number;
  locator: Observation['locator'] | null;
}
interface Page {
  scope: Scope;
  controller: AbortController;
  position?: Position;
  opening?: Promise<Position | undefined>;
  writes: Promise<void>;
}

const TIMEOUT_MS = 8000;

function deadline(signal: AbortSignal): AbortSignal {
  return AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]);
}

function url(scope: Scope) {
  return '/api/courses/' + encodeURIComponent(scope.course) + '/learning-position';
}

/** Keep activity best-effort. Playback and on-device bookmarks have their own lifecycle. */
export function useLearningPosition(scope: () => Scope | undefined, kind: Kind) {
  let page: Page | undefined;

  function reset() {
    page?.controller.abort();
    page = undefined;
  }

  function getPage() {
    const current = scope();
    if (!current) return;
    page ??= { scope: current, controller: new AbortController(), writes: Promise.resolve() };
    return page;
  }

  function read(current: Page): Promise<Position | undefined> {
    if (current.position) return Promise.resolve(current.position);
    const { signal } = current.controller;
    current.opening ??= (async () => {
      const identity = await readSession(deadline(signal));
      if (identity.guest || identity.owner !== current.scope.owner || signal.aborted) return;
      const response = await fetch(url(current.scope) + '?kind=' + kind, {
        credentials: 'same-origin', cache: 'no-store', signal: deadline(signal),
      });
      if (!response.ok || signal.aborted) return;
      const result: Position = await response.json();
      if (!signal.aborted && result.course_id === current.scope.course
        && typeof result.lease === 'string' && typeof result.course_version === 'string'
        && Number.isSafeInteger(result.position_revision)) {
        current.position = result;
        return result;
      }
    })().catch(() => undefined).finally(() => { current.opening = undefined; });
    return current.opening;
  }

  async function latest() {
    const current = getPage();
    return current ? (await read(current))?.locator : undefined;
  }

  function record(observation: Observation) {
    const current = getPage();
    if (!current || !navigator.onLine || observation.locator.kind !== kind) return;
    const { signal } = current.controller;
    // Generate one key per UI action, including transport retries.
    const key = crypto.randomUUID();
    const observedAt = performance.now();
    current.writes = current.writes.then(async () => {
      if (signal.aborted || !navigator.onLine || performance.now() - observedAt >= 86_400_000) return;
      const position = await read(current);
      if (!position || signal.aborted) return;
      const identity = await readSession(deadline(signal));
      if (identity.guest || identity.owner !== current.scope.owner || signal.aborted) {
        reset();
        return;
      }
      const options: RequestInit = {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key, 'X-CSRF-Token': identity.csrf },
        body: JSON.stringify({
          course_version: position.course_version, lease: position.lease,
          position_revision: position.position_revision, ...observation,
        }),
      };
      const send = () => fetch(url(current.scope), { ...options, signal: deadline(signal) });
      const response = await send().catch(error => {
        if (signal.aborted || !navigator.onLine) throw error;
        return send();
      });
      if (signal.aborted) return;
      if (!response.ok) {
        reset();
        if (response.status === 409) void latest();
        return;
      }
      const receipt = await response.json();
      if (!signal.aborted && receipt.position_revision === position.position_revision + 1) {
        current.position = { ...position, position_revision: receipt.position_revision, locator: observation.locator };
      }
    }).catch(() => { if (!signal.aborted) reset(); });
  }

  watch(() => {
    const value = scope();
    return value ? value.owner + ':' + value.course : undefined;
  }, reset, { flush: 'sync' });
  onBeforeUnmount(reset);
  return { latest, record };
}
