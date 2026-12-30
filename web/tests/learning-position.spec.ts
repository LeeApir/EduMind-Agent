import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent, ref } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useLearningPosition } from '../src/lessons/learningPosition';

const position = { course_id: 'stack', course_version: 'v1', lease: 'tab-lease', position_revision: 3, locator: null };
const observation = { action: 'scene_playback', locator: { kind: 'classroom', scene: 'scene-1' } } as const;
const session = (owner: string) => Response.json({
  user: { id: owner, is_guest: false }, csrf_token: owner + '-csrf',
});
const positionUrl = '/api/courses/stack/learning-position';

function screen() {
  const scope = ref({ owner: 'learner', course: 'stack' });
  let positionClient!: ReturnType<typeof useLearningPosition>;
  const wrapper = mount(defineComponent({
    setup() {
      positionClient = useLearningPosition(() => scope.value, 'classroom');
      return () => null;
    },
  }));
  return { wrapper, positionClient, scope };
}

afterEach(() => vi.unstubAllGlobals());

describe('material activity observation', () => {
  it('opens a lease without recording playback, then retries one action with its original payload', async () => {
    const requests: RequestInit[] = [];
    const send = vi.fn<typeof fetch>(async (path, init) => {
      if (path === '/api/auth/session') return session('learner');
      if (path === positionUrl + '?kind=classroom') return Response.json(position);
      expect(path).toBe(positionUrl);
      requests.push(init!);
      if (requests.length === 1) throw new TypeError('connection ended');
      return Response.json({ position_revision: requests.length === 2 ? 4 : 5 });
    });
    vi.stubGlobal('fetch', send);
    const { wrapper, positionClient } = screen();
    try {
      await positionClient.latest();
      expect(requests).toHaveLength(0);
      positionClient.record(observation);
      await flushPromises();
      expect(requests).toHaveLength(2);
      expect(requests[0]?.headers).toEqual(requests[1]?.headers);
      expect(requests[0]?.body).toBe(requests[1]?.body);
      expect(JSON.parse(String(requests[0]?.body))).toEqual({
        ...observation, course_version: 'v1', lease: 'tab-lease', position_revision: 3,
      });
      positionClient.record({ ...observation, locator: { kind: 'classroom', scene: 'scene-2' } });
      await flushPromises();
      expect(JSON.parse(String(requests[2]?.body)).position_revision).toBe(4);
    } finally {
      wrapper.unmount();
    }
  });

  it('discards queued observations after a revision conflict', async () => {
    const posts: RequestInit[] = [];
    vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (path, init) => {
      if (path === '/api/auth/session') return session('learner');
      if (path === positionUrl + '?kind=classroom') return Response.json(position);
      posts.push(init!);
      return Response.json({ code: 'POSITION_CHANGED' }, { status: 409 });
    }));
    const { wrapper, positionClient } = screen();
    try {
      positionClient.record(observation);
      positionClient.record({ ...observation, locator: { kind: 'classroom', scene: 'scene-2' } });
      await flushPromises();
      expect(posts).toHaveLength(1);
    } finally {
      wrapper.unmount();
    }
  });

  it('cancels a stale read on account change before sending any observation', async () => {
    let pending!: (response: Response) => void;
    let signal: AbortSignal | null | undefined;
    const send = vi.fn<typeof fetch>(async (path, init) => {
      if (path === '/api/auth/session') return session('learner');
      if (path === positionUrl + '?kind=classroom') {
        signal = init?.signal;
        return new Promise(resolve => { pending = resolve; });
      }
      throw new Error('stale observation should not post');
    });
    vi.stubGlobal('fetch', send);
    const { wrapper, positionClient, scope } = screen();
    try {
      positionClient.record(observation);
      await flushPromises();
      expect(pending).toBeTypeOf('function');
      scope.value = { owner: 'other', course: 'stack' };
      expect(signal?.aborted).toBe(true);
      pending(Response.json(position));
      await flushPromises();
      positionClient.record(observation);
      await flushPromises();
      expect(send.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0);
    } finally {
      wrapper.unmount();
    }
  });
});
