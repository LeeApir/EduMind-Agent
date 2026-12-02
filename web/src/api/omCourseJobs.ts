import { command, FreeCourseError } from './freeCourses';

export const omJobStages = ['outline', 'scene-content', 'scene-actions', 'assembly'] as const;
type Stage = typeof omJobStages[number];
const states = ['queued', 'running', 'succeeded', 'failed'] as const;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export interface OmCourseJob {
  job_id: string;
  course_id: string;
  goal: string;
  status: typeof states[number];
  stage: Stage | null;
  error_code: string | null;
}

async function request(path: string, init: RequestInit): Promise<OmCourseJob> {
  const response = await fetch(`/api/om-course-jobs${path}`, {
    credentials: 'same-origin', cache: 'no-store', ...init,
  });
  const value = await response.json().catch(() => null);
  if (!response.ok) {
    throw new FreeCourseError(response.status, typeof value?.code === 'string' ? value.code : '');
  }
  if (!value || typeof value.job_id !== 'string' || !uuid.test(value.job_id)
    || typeof value.course_id !== 'string' || !uuid.test(value.course_id)
    || typeof value.goal !== 'string' || !value.goal.trim() || !states.includes(value.status)
    || (value.stage !== null && !omJobStages.includes(value.stage))
    || (value.error_code !== null && typeof value.error_code !== 'string')) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return value;
}

export async function submitOmCourseJob(goal: string, csrf: string, key: string) {
  const job = await request('', command(csrf, key, { goal }));
  if (job.goal !== goal) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export async function readOmCourseJob(courseId: string, signal?: AbortSignal) {
  const job = await request(`/${encodeURIComponent(courseId)}`, { signal });
  if (job.course_id !== courseId) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}
