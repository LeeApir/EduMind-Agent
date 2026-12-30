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

it('negotiates protocol 2 and reads progress beyond the legacy call ceiling', async () => {
  const future = { ...running, scheduler_version: 2, revision: 44, policy: 'step',
    budget: null, resume_available: false, progress: { ...running.progress, calls_used: 28, call_limit: null } };
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ job: future, classroom: artifact }))
    .mockResolvedValueOnce(Response.json({ job: { ...future, scheduler_version: 1 }, classroom: artifact }))
    .mockResolvedValueOnce(Response.json({
      job: { ...future, progress: { ...future.progress, scene_order: 1 } }, classroom: artifact,
    }))
    .mockResolvedValueOnce(Response.json({ code: 'CLIENT_UPGRADE_REQUIRED' }, { status: 409 }));
  vi.stubGlobal('fetch', fetch);
  expect((await readClassroomProgress(course)).job.progress?.calls_used).toBe(28);
  expect((fetch.mock.calls[0][1].headers as Headers).get('X-Course-Protocol')).toBe('2');
  await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'CLIENT_UPGRADE_REQUIRED' });
});

it('uses each branch revision and repeats a command with the original revision', async () => {
  const { resumeCourseGenerationJob, requestHandout } = await import('../src/api/courseGenerationJobs');
  const future = { ...running, scheduler_version: 2, revision: 45, policy: 'step',
    budget: null, resume_available: false, progress: { ...running.progress, calls_used: 28, call_limit: null } };
  const fetch = vi.fn().mockImplementation(async (path: string, _init: RequestInit) => Response.json(path.endsWith('/resume')
    ? future : { course_id: course, scheduler_version: 2, policy: 'step', revision: 9, status: 'running',
      calls_used: 2, retry_available: false, draft: null }));
  vi.stubGlobal('fetch', fetch);
  for (let attempt = 0; attempt < 2; attempt++) {
    await resumeCourseGenerationJob(course, 'csrf', 'class-key', undefined, 44);
    await requestHandout(course, new AbortController().signal, { csrf: 'csrf', key: 'handout-key', revision: 7 });
  }
  await resumeCourseGenerationJob(course, 'csrf', 'bound', undefined, 44, true, 'permission');
  expect(JSON.parse(String(fetch.mock.calls[4]![1].body))).toEqual({
    account_permission_id: 'permission', accept_duplicate_charge: true,
  });
  expect(fetch.mock.calls.slice(0, 4).map(call => {
    const headers = (call[1] as RequestInit).headers as Headers;
    return [headers.get('X-Course-Protocol'), headers.get('X-Course-Revision'), headers.get('Idempotency-Key')];
  })).toEqual([['2', '44', 'class-key'], ['2', '7', 'handout-key'],
    ['2', '44', 'class-key'], ['2', '7', 'handout-key']]);
});

it('describes an explicit trial limit without hiding the original playback failure', async () => {
  const { generationFailure, continuationHint, canContinue } = await import('../src/lessons/generationStatus');
  const job = { ...running, status: 'failed' as const, stage: 'scene-actions' as const,
    error_code: 'ENGINE_REJECTED_OUTPUT', diagnostic: { reason: 'INVALID_ACTION_TARGET' },
    scheduler_version: 2 as const, policy: 'step' as const, revision: 44,
    resume_available: false, resume_blocker: 'TRIAL_CALL_LIMIT', budget: null,
    progress: undefined };
  expect(generationFailure(job)).toBe('教师演示找不到对应的画面内容。');
  expect(continuationHint(job, 19)).toContain('当前无法续做');
  expect(continuationHint(job, 19)).not.toMatch(/试验|额度|请求次数|TRIAL_/);
  expect(continuationHint(job, 19)).toContain('前 19 幕');
  expect(canContinue(job)).toBe(false);
});

it('keeps completed scenes available while waiting for server permission to resume', async () => {
  const { continuationHint, canContinue } = await import('../src/lessons/generationStatus');
  const job = { ...running, status: 'failed' as const, error_code: 'PROVIDER_RATE_LIMITED',
    resume_available: false, resume_blocker: 'RETRY_AFTER' };
  expect(canContinue(job)).toBe(false);
  expect(continuationHint(job, 2)).toContain('稍后再继续生成');
  expect(continuationHint(job, 2)).toContain('前 2 幕');
  expect(canContinue({ ...job, resume_available: true, resume_blocker: null })).toBe(true);
});

it('drops older branch snapshots and confirms changed permissions with a full reread', async () => {
  const { followSnapshot, fixedClassroomJob } = await import('../src/lessons/courseSnapshots');
  const current = { ...running, status: 'failed' as const, stage: 'scene-content' as const,
    scheduler_version: 2 as const, revision: 44, policy: 'step' as const,
    resume_available: false, resume_blocker: 'RETRY_AFTER' };
  const read = vi.fn().mockResolvedValue({ ...current, revision: 42 });
  expect(await followSnapshot(current, read, item => item, fixedClassroomJob)).toBeUndefined();
  expect(read).toHaveBeenCalledTimes(1);

  const ready = { ...current, resume_available: true, resume_blocker: null };
  read.mockReset().mockResolvedValue(ready);
  expect(await followSnapshot(current, read, item => item, fixedClassroomJob)).toEqual(ready);
  expect(read).toHaveBeenCalledTimes(2);

  read.mockReset().mockResolvedValue({ ...ready, stage: 'scene-actions' });
  await expect(followSnapshot(current, read, item => item, fixedClassroomJob))
    .rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  expect(read).toHaveBeenCalledTimes(2);
});

it('uses a newer full snapshot across a revision gap and preserves legacy GET playback', async () => {
  const { followSnapshot, fixedHandout } = await import('../src/lessons/courseSnapshots');
  const handout = { course_id: course, scheduler_version: 2 as const, policy: 'step' as const,
    revision: 3, calls_used: 1, status: 'running' as const, retry_available: false,
    error: null, draft: null };
  const read = vi.fn().mockResolvedValue({ ...handout, revision: 12, calls_used: 2 });
  expect((await followSnapshot(handout, read, item => item, fixedHandout))?.revision).toBe(12);
  expect(read).toHaveBeenCalledTimes(1);
  const legacy = { ...handout, scheduler_version: 1 as const, policy: null, revision: null };
  read.mockReset().mockResolvedValue({ ...legacy, status: 'failed' });
  expect((await followSnapshot(legacy, read, item => item, fixedHandout))?.status).toBe('failed');
  expect(read).toHaveBeenCalledTimes(1);
});

it.each([
  ['capacity_busy', '生成服务正忙'], ['provider_cooling', '限流'],
  ['authorization_required', '需要重新确认生成授权'], ['service_unavailable', '联系管理员'],
  ['protection_wait', '等待进度更新'], ['retry_backoff', '等待重试'],
] as const)('keeps %s read-only even after the projected time', async (reason, message) => {
  const { recoverySummary, canContinue } = await import('../src/lessons/generationStatus');
  const blocked = { ...running, status: 'failed' as const, stage: null, resume_available: true,
    continuation: { next: { kind: 'content' as const, scene_order: 2 }, reason, retry_at: '2020-01-01T00:00:00Z' } };
  expect(canContinue(blocked)).toBe(false);
  expect(recoverySummary(blocked)).toContain(message);
  expect(recoverySummary(blocked)).toContain('第 2 幕课件');
  expect(recoverySummary(blocked)).not.toContain(reason);
});

it.each([{ confirm_cost: 'true' }, { reason: 'UNKNOWN' }, { retry_at: 'bad' }, { next: { kind: 'actions', scene_order: 0 } }])(
  'rejects malformed continuation projections %j', async invalid => {
    const next = { kind: 'actions', scene_order: 2 };
    const job = { ...running, scheduler_version: 2, policy: 'step', revision: 4, resume_available: true,
      status: 'failed', budget: null, progress: { ...running.progress, call_limit: null },
      continuation: { next, reason: 'cost_confirmation', ...invalid } };
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ job, classroom: artifact })));
    await expect(readClassroomProgress(course)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  });
