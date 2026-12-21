import { afterEach, describe, expect, it, vi } from 'vitest';
import { readClassroomProgress } from '../src/api/courseGenerationJobs';
import { readGeneratedPosition, saveGeneratedPosition } from '../src/lessons/bookmark';

const course = 'e2f8e4d2-a249-4e92-9079-814ec966f703';
const job = '77f1dc14-d442-42c1-8404-017d7cda2f8f';
const outlines = [
  { id: 'a', order: 1, title: '第一幕', type: 'slide' },
  { id: 'b', order: 2, title: '第二幕', type: 'slide' },
];
const firstScene = {
  id: 'scene-a', outlineId: 'a', stageId: course, title: '第一幕', order: 1,
  type: 'slide', actions: [{ type: 'speech', text: '讲解' }],
  content: { type: 'slide', canvas: { elements: [] } },
};
const running = {
  job_id: job, course_id: course, goal: '学习', status: 'running',
  stage: 'scene-content', error_code: null,
  progress: { scenes: outlines, completed: 1, scene_order: 2, calls_used: 4, call_limit: 25 },
};
const artifact = { title: '课程', language_directive: '中文', outlines, scenes: [firstScene] };
afterEach(() => vi.unstubAllGlobals());

describe('progressive classroom identity and committed scenes', () => {
  it('reads a prefix but requires a complete artifact on success', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({ job: running, classroom: artifact }))
      .mockResolvedValueOnce(Response.json({ job: { ...running, status: 'succeeded' }, classroom: artifact }));
    vi.stubGlobal('fetch', fetch);
    expect((await readClassroomProgress(course)).classroom).toEqual(artifact);
    await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  });

  it('accepts a legacy complete artifact saved before outline checkpoints existed', async () => {
    const old = { title: '课程', language_directive: '中文', scene: firstScene };
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({
      job: { ...running, status: 'succeeded', progress: null }, classroom: old,
    })));
    expect((await readClassroomProgress(course)).classroom).toEqual(old);
  });

  it('rejects a mismatched course fragment and scopes the remembered scene to owner and job', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({
      job: running, classroom: { ...artifact, scenes: [{ ...firstScene, stageId: 'other' }] },
    })));
    await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
    const positions = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => positions.get(key) ?? null,
      setItem: (key: string, value: string) => positions.set(key, value),
    });
    saveGeneratedPosition('owner', course, job, 'b');
    expect(readGeneratedPosition('owner', course, job)).toBe('b');
    expect(readGeneratedPosition('other', course, job)).toBeUndefined();
    expect(readGeneratedPosition('owner', course, 'other-job')).toBeUndefined();
  });
});

it('separates playback action offsets and handout anchors by identity, course and job', async () => {
  const { coursePositions } = await import('../src/lessons/bookmark');
  const saved = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value),
  });
  const current = coursePositions('u', course, job);
  current.saveSpeech('a', { id: 'line-2', elapsed: 1250 });
  current.saveReading('case-b', 72);
  expect(current.speech('a')).toEqual({ id: 'line-2', elapsed: 1250 });
  expect(current.reading()).toEqual({ anchor: 'case-b', offset: 72 });
  for (const other of [coursePositions('v', course, job), coursePositions('u', 'other', job),
    coursePositions('u', course, 'other')]) {
    expect(other.speech('a')).toBeUndefined();
    expect(other.reading()).toBeUndefined();
  }
});
