import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import CourseLibraryCover from '../src/components/CourseLibraryCover.vue';
import { coverPath, type PersonalCourse } from '../src/api/courseLibrary';

const item: PersonalCourse = {
  course_id: 'stack', course_version: 1, display_title: '栈', recent_at: null, generated_at: null,
  last_studied_at: null, classroom: { state: 'ready', saved_scenes: 3, planned_scenes: 3, playable: true },
  cover: { kind: 'first_scene', key: 'stack-v1' }, quiz: { state: 'ready' }, actions: ['open_course'],
  revision: 1, resume_reason: null, folder_id: null, position: null,
};
const props = { owner: 'alpha', item };
function png() {
  return new Response(new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), { headers: { 'Content-Type': 'image/png' } });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('rejects unsafe keys and binds shared covers to the exact node', () => {
  expect(coverPath({ ...item, cover: { kind: 'first_scene', key: '../bad' } })).toBeUndefined();
  expect(coverPath({
    release_id: 'release', node_id: 'a&b', course_version: 'v1', display_title: '栈',
    approved_at: '', actions: ['open_shared'], cover: item.cover,
  })).toBe('/api/course-library/covers/shared/release?key=stack-v1&node=a%26b');
});

it('aborts stale reads, drops late bytes and revokes URLs on version and owner changes', async () => {
  let finish!: (value: Response) => void;
  const fetchCover = vi.fn<typeof fetch>().mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockImplementation(async () => png());
  const create = vi.fn().mockReturnValueOnce('blob:second').mockReturnValueOnce('blob:third');
  const revoke = vi.fn();
  vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: revoke });
  vi.stubGlobal('fetch', fetchCover);
  const w = mount(CourseLibraryCover, { props });
  await w.setProps({ item: { ...item, course_version: 2 } });
  await flushPromises();
  expect(fetchCover.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  finish(png());
  await flushPromises();
  expect(create).toHaveBeenCalledTimes(1);
  await w.get('img').trigger('load');
  expect(w.text()).not.toContain('EduMind');
  await w.setProps({ owner: 'beta' });
  expect(revoke).toHaveBeenCalledWith('blob:second');
  await flushPromises();
  expect(w.get('img').attributes('src')).toBe('blob:third');
  await w.get('img').trigger('error');
  expect(w.text()).toContain('EduMind');
  expect(revoke).toHaveBeenCalledWith('blob:third');
  w.unmount();
});

it('keeps the renamed fallback on unavailable or non-PNG responses', async () => {
  for (const response of [new Response(null, { status: 204 }), new Response(null, { status: 404 }),
    new Response('<svg/>', { headers: { 'Content-Type': 'image/svg+xml' } })]) {
    const read = vi.fn(async () => response);
    vi.stubGlobal('fetch', read);
    const w = mount(CourseLibraryCover, { props });
    await flushPromises();
    await w.setProps({ item: { ...item, display_title: '新标题' } });
    expect(w.find('img').exists()).toBe(false);
    expect(w.text()).toContain('新标题');
    expect(read).toHaveBeenCalledTimes(1);
    w.unmount();
  }
});

it('checks only the visible running card and stops after an interruption', async () => {
  vi.useFakeTimers();
  const running: PersonalCourse = { ...item, cover: { kind: 'default' }, classroom: { ...item.classroom, state: 'running' } };
  const failed: PersonalCourse = { ...item, classroom: { ...item.classroom, state: 'failed' } };
  const read = vi.fn(async (path: string) => path.includes('/covers/') ? new Response(null, { status: 204 }) : Response.json(failed));
  vi.stubGlobal('fetch', read);
  const w = mount(CourseLibraryCover, { props: { ...props, item: running } });
  await vi.advanceTimersByTimeAsync(5000);
  expect(w.emitted('updated')).toEqual([[failed]]);
  await w.setProps({ item: failed });
  await vi.advanceTimersByTimeAsync(15000);
  expect(read.mock.calls.map(([path]) => path)).toEqual([
    '/api/course-library/courses/stack', '/api/course-library/covers/personal/stack?key=stack-v1',
  ]);
  w.unmount();
});
