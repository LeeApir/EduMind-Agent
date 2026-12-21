import { command, FreeCourseError, type PlannedClassroomScene } from './freeCourses';

export const generationJobStages = ['outline', 'scene-content', 'scene-actions', 'assembly'] as const;
type Stage = typeof generationJobStages[number];
const states = ['queued', 'running', 'succeeded', 'failed'] as const;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export interface CourseGenerationJob {
  job_id: string;
  course_id: string;
  goal: string;
  status: typeof states[number];
  stage: Stage | null;
  error_code: string | null;
  resume_available?: boolean;
  progress?: CourseGenerationProgress | null;
}

interface CourseGenerationProgress {
  scenes: PlannedClassroomScene[];
  completed: number;
  scene_order: number | null;
  calls_used: number;
  call_limit: number;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_reported_calls: number;
  issues?: { order: number; capability: string }[];
}

function validProgress(progress: CourseGenerationProgress): boolean {
  const count = (value: number) => Number.isInteger(value) && value >= 0;
  return Array.isArray(progress.scenes) && progress.scenes.every((scene, index) =>
    scene && scene.order === index + 1 && typeof scene.id === 'string'
    && typeof scene.title === 'string' && typeof scene.type === 'string')
    && count(progress.completed) && progress.completed <= progress.scenes.length
    && (progress.scene_order === null || progress.scene_order === progress.completed + 1
      && progress.scene_order <= progress.scenes.length)
    && count(progress.calls_used) && count(progress.call_limit) && progress.calls_used <= progress.call_limit
    && (progress.issues === undefined || Array.isArray(progress.issues)
      && progress.issues.every(issue => issue && count(issue.order) && issue.order > 0
        && issue.order <= progress.scenes.length && typeof issue.capability === 'string'));
}

async function requestJson(path: string, init: RequestInit) {
  const response = await fetch(`/api/om-course-jobs${path}`, {
    credentials: 'same-origin', cache: 'no-store', ...init,
  });
  const value = await response.json().catch(() => null);
  if (!response.ok) {
    throw new FreeCourseError(response.status, typeof value?.code === 'string' ? value.code : '');
  }
  return value;
}

function parseJob(value: CourseGenerationJob | null): CourseGenerationJob {
  if (!value || typeof value.job_id !== 'string' || !uuid.test(value.job_id)
    || typeof value.course_id !== 'string' || !uuid.test(value.course_id)
    || typeof value.goal !== 'string' || !value.goal.trim() || !states.includes(value.status)
    || (value.stage !== null && !generationJobStages.includes(value.stage))
    || (value.error_code !== null && typeof value.error_code !== 'string')
    || (value.resume_available !== undefined && typeof value.resume_available !== 'boolean')
    || (value.progress != null && !validProgress(value.progress))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return value;
}

async function request(path: string, init: RequestInit): Promise<CourseGenerationJob> {
  return parseJob(await requestJson(path, init));
}

export async function listUnfinishedGenerationJobs(signal?: AbortSignal): Promise<CourseGenerationJob[]> {
  const value: unknown = await requestJson('', { signal });
  if (!Array.isArray(value) || value.length > 20) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return value.map(parseJob);
}

export async function submitCourseGenerationJob(goal: string, csrf: string, key: string) {
  const job = await request('', command(csrf, key, { goal }));
  if (job.goal !== goal) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export async function readCourseGenerationJob(courseId: string, signal?: AbortSignal) {
  const job = await request(`/${encodeURIComponent(courseId)}`, { signal });
  if (job.course_id !== courseId) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export async function resumeCourseGenerationJob(courseId: string, csrf: string, key: string, signal?: AbortSignal) {
  const job = await request(`/${encodeURIComponent(courseId)}/resume`, {
    method: 'POST', headers: { 'X-CSRF-Token': csrf, 'Idempotency-Key': key }, signal,
  });
  if (job.course_id !== courseId) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}
