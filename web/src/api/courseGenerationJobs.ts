import { command, FreeCourseError, verifiedClassroom, type GeneratedClassroom, type PlannedClassroomScene } from './freeCourses';

export const generationJobStages = ['outline', 'scene-content', 'scene-actions', 'assembly'] as const;
type Stage = typeof generationJobStages[number];
const states = ['queued', 'running', 'succeeded', 'failed'] as const;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export interface PlaybackDiagnostic {
  reason: string;
  field?: string | null;
  element?: number | null;
  row?: number | null;
  cell?: number | null;
  action?: number | null;
  action_type?: "speech" | "widget_highlight" | "widget_annotation" | "widget_reveal" | "widget_setState" | null;
}

export interface SharedGenerationBudget {
  call_limit: number;
  classroom_calls: number;
  handout_calls: number;
  remaining_calls: number;
  classroom_minimum_calls: number;
  handout_minimum_calls: number;
  prompt_byte_limit: number;
  classroom_prompt_bytes: number;
  handout_prompt_bytes: number;
  remaining_prompt_bytes: number;
  last_denied_prompt_bytes: number;
}

interface CourseBranchProtocol {
  auto_recovering?: boolean;
  scheduler_version?: 1 | 2;
  policy?: 'limited' | 'step' | null;
  revision?: number | null;
}

export interface CourseCommand {
  key: string;
  revision?: number;
  permission?: string;
}

const count = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;

function validBranch(value: CourseBranchProtocol) {
  if (value.scheduler_version === 2) {
    return ['limited', 'step'].includes(value.policy ?? '') && count(value.revision);
  }
  return (value.scheduler_version === undefined || value.scheduler_version === 1)
    && value.policy == null && value.revision == null;
}

export function savedCourseCommand(value: unknown): CourseCommand | undefined {
  if (typeof value === 'string' && value) return { key: value };
  if (!value || typeof value !== 'object' || !('key' in value) || typeof value.key !== 'string'
    || !value.key || ('revision' in value && !count(value.revision))) return undefined;
  return { key: value.key, ...('permission' in value && typeof value.permission === 'string' ? { permission: value.permission } : {}), ...('revision' in value ? { revision: value.revision as number } : {}) };
}

const reasons = ['retry_backoff', 'protection_wait', 'capacity_busy', 'provider_cooling',
  'service_unavailable', 'authorization_required', 'cost_confirmation', 'step_attention'] as const;

export interface Continuation {
  next: { kind: 'outline' | 'content' | 'actions' | 'assemble' | 'publish'; scene_order: number | null } | null;
  reason: typeof reasons[number] | null;
  retry_at?: string | null;
  confirm_cost?: boolean | null;
}

function validContinuation(value: Continuation) {
  const { next, reason, retry_at, confirm_cost } = value;
  return (reason === null || reasons.includes(reason))
    && (confirm_cost == null || typeof confirm_cost === 'boolean')
    && (retry_at == null || (typeof retry_at === 'string' && Number.isFinite(Date.parse(retry_at))))
    && (next === null || (next && ['outline', 'content', 'actions', 'assemble', 'publish'].includes(next.kind)
      && (['outline', 'publish'].includes(next.kind) ? next.scene_order === null
        : count(next.scene_order) && next.scene_order > 0)));
}

export interface CourseGenerationJob extends CourseBranchProtocol {
  job_id: string;
  course_id: string;
  goal: string;
  task_engine_mode?: boolean;
  status: typeof states[number];
  stage: Stage | null;
  error_code: string | null;
  continuation?: Continuation | null;
  resume_available?: boolean;
  diagnostic?: PlaybackDiagnostic | null;
  budget?: SharedGenerationBudget | null;
  resume_blocker?: string | null;
  progress?: CourseGenerationProgress | null;
}

interface CourseGenerationProgress {
  scenes: PlannedClassroomScene[];
  completed: number;
  scene_order: number | null;
  calls_used: number;
  call_limit: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_reported_calls: number;
  issues?: { order: number; capability: string }[];
}

function validProgress(progress: CourseGenerationProgress, unlimited: boolean): boolean {
  return Array.isArray(progress.scenes) && progress.scenes.every((scene, index) =>
    scene && scene.order === index + 1 && typeof scene.id === 'string'
    && typeof scene.title === 'string' && typeof scene.type === 'string')
    && new Set(progress.scenes.map(scene => scene.id)).size === progress.scenes.length
    && count(progress.completed) && progress.completed <= progress.scenes.length
    && (progress.scene_order === null || progress.scene_order === progress.completed + 1
      && progress.scene_order <= progress.scenes.length)
    && count(progress.calls_used) && (unlimited ? progress.call_limit === null
      : count(progress.call_limit) && progress.calls_used <= progress.call_limit)
    && (progress.issues === undefined || Array.isArray(progress.issues)
      && progress.issues.every(issue => issue && count(issue.order) && issue.order > 0
        && issue.order <= progress.scenes.length && typeof issue.capability === 'string'));
}

function validBudget(budget: SharedGenerationBudget): boolean {
  const counts: (keyof SharedGenerationBudget)[] = [
    'call_limit', 'classroom_calls', 'handout_calls', 'remaining_calls',
    'classroom_minimum_calls', 'handout_minimum_calls', 'prompt_byte_limit',
    'classroom_prompt_bytes', 'handout_prompt_bytes', 'remaining_prompt_bytes', 'last_denied_prompt_bytes',
  ];
  return counts.every(key => Number.isInteger(budget[key]) && budget[key] >= 0)
    && budget.remaining_calls === Math.max(0, budget.call_limit - budget.classroom_calls - budget.handout_calls)
    && budget.remaining_prompt_bytes === Math.max(0,
      budget.prompt_byte_limit - budget.classroom_prompt_bytes - budget.handout_prompt_bytes);
}

async function requestJson(path: string, init: RequestInit) {
  const headers = new Headers(init.headers);
  headers.set('X-Course-Protocol', '2');
  const response = await fetch(`/api/om-course-jobs${path}`, {
    credentials: 'same-origin', cache: 'no-store', ...init, headers,
  });
  const value = await response.json().catch(() => null);
  if (!response.ok) {
    throw new FreeCourseError(response.status, typeof value?.code === 'string' ? value.code : '');
  }
  return value;
}

function parseJob(value: CourseGenerationJob | null): CourseGenerationJob {
  const v2 = value?.scheduler_version === 2;
  const unlimited = v2 && value.policy === 'step';
  if (!value || !validBranch(value) || typeof value.job_id !== 'string' || !uuid.test(value.job_id)
    || typeof value.course_id !== 'string' || !uuid.test(value.course_id)
    || typeof value.goal !== 'string' || !value.goal.trim() || !states.includes(value.status)
    || (value.stage !== null && !generationJobStages.includes(value.stage))
    || (value.error_code !== null && typeof value.error_code !== 'string')
    || (value.continuation != null && (!unlimited || !validContinuation(value.continuation)))
    || (value.resume_available !== undefined && typeof value.resume_available !== 'boolean')
    || (value.task_engine_mode !== undefined && typeof value.task_engine_mode !== 'boolean')
    || (v2 && (!value.progress || typeof value.resume_available !== 'boolean'
      || (unlimited ? value.budget !== null : value.budget == null
        || value.budget.call_limit !== value.progress.call_limit
        || value.budget.classroom_calls !== value.progress.calls_used)
      || (value.status === 'succeeded' && (value.progress.completed === 0
        || value.progress.completed !== value.progress.scenes?.length))))
    || (value.progress != null && !validProgress(value.progress, unlimited))
    || (value.budget != null && !validBudget(value.budget))
    || (value.resume_blocker != null && typeof value.resume_blocker !== 'string')) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  if (!v2 && value.resume_available && (value.budget === undefined || value.resume_blocker === undefined)) {
    return { ...value, resume_available: false };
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
  if (job.goal !== goal || job.task_engine_mode) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export async function readCourseGenerationJob(courseId: string, signal?: AbortSignal) {
  const job = await request(`/${encodeURIComponent(courseId)}`, { signal });
  if (job.course_id !== courseId) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export async function resumeCourseGenerationJob(courseId: string, csrf: string, key: string, signal?: AbortSignal, revision?: number, acceptCost = false, permission?: string) {
  const job = await request(`/${encodeURIComponent(courseId)}/resume`, {
    method: 'POST',
    ...(acceptCost || permission ? { body: JSON.stringify({
      ...(acceptCost ? { accept_duplicate_charge: true } : {}),
      ...(permission ? { account_permission_id: permission } : {}),
    }) } : {}),
    headers: { 'X-CSRF-Token': csrf, 'Idempotency-Key': key,
      ...(acceptCost || permission ? { 'Content-Type': 'application/json' } : {}),
      ...(revision === undefined ? {} : { 'X-Course-Revision': String(revision) }) }, signal,
  });
  if (job.course_id !== courseId) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return job;
}

export interface ClassroomProgress {
  job: CourseGenerationJob;
  classroom: GeneratedClassroom | null;
}

export async function readClassroomProgress(courseId: string, signal?: AbortSignal): Promise<ClassroomProgress> {
  const value = await requestJson(`/${encodeURIComponent(courseId)}/classroom`, { signal });
  const job = parseJob(value?.job);
  const classroom: GeneratedClassroom | null = value.classroom;
  const progress = job.progress;
  const validClassroom = job.course_id === courseId && classroom
    && await verifiedClassroom(classroom, courseId, job.status !== 'succeeded');
  // Older published jobs predate persisted plans. Their artifact remains the
  // source of truth and is played through the complete-course entry.
  if (job.scheduler_version !== 2 && job.course_id === courseId && job.status === 'succeeded'
    && classroom && validClassroom
    && (!progress?.scenes.length || classroom.scene)) {
    return { job, classroom };
  }
  if (job.course_id !== courseId
    || (classroom === null ? Boolean(progress?.scenes.length) || job.status === 'succeeded'
      : !classroom || !validClassroom
        || !classroom.scenes || classroom.scenes.length !== progress?.completed
        || classroom.outlines.length !== progress.scenes.length
        || classroom.outlines.some((scene, i) => {
          const planned = progress.scenes[i];
          return scene.id !== planned.id || scene.order !== planned.order
            || scene.title !== planned.title || scene.type !== planned.type;
        }))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return { job, classroom };
}

export interface HandoutDraft {
  version: 'edumind.course-handout.v1';
  core: { title: string; paragraphs: string[]; outlineIds: string[] }[];
  cases: { outlineId: string; question: string }[];
  summary: string;
  reflection: { question: string; hint: string; analysis: string };
  reading: { title: string; location: string; extension: string }[];
}
export interface Handout extends CourseBranchProtocol {
  calls_used?: number;
  course_id: string;
  status: 'waiting' | 'queued' | 'running' | 'failed' | 'unavailable' | 'ready';
  retry_available: boolean;
  retry_blocker?: "CALL_BUDGET" | "INPUT_BUDGET" | "BUDGET"
    | "TRIAL_AUTHORIZATION_UNAVAILABLE" | "TRIAL_CALL_LIMIT" | "TRIAL_INPUT_LIMIT" | "TRIAL_TOKEN_LIMIT"
    | "RETRY_AFTER" | null;
  error: string | null;
  draft: HandoutDraft | null;
}

export async function requestHandout(course: string, signal: AbortSignal, retry?: { csrf: string } & CourseCommand): Promise<Handout> {
  const path = '/' + encodeURIComponent(course) + '/handout';
  const result: Handout = await requestJson(path + (retry ? '/retry' : ''), retry ? {
    signal, method: 'POST',
    ...(retry.permission ? { body: JSON.stringify({ account_permission_id: retry.permission }) } : {}),
    headers: { ...(retry.permission ? { 'Content-Type': 'application/json' } : {}), 'X-CSRF-Token': retry.csrf, 'Idempotency-Key': retry.key,
      ...(retry.revision === undefined ? {} : { 'X-Course-Revision': String(retry.revision) }) },
  } : { signal });
  const draft = result?.draft;
  if (result?.course_id !== course || !validBranch(result)
    || (result.scheduler_version === 2 && (!count(result.calls_used) || typeof result.retry_available !== 'boolean'))
    || !['waiting', 'queued', 'running', 'failed', 'unavailable', 'ready'].includes(result.status)
    || (result.status === 'ready' ? !draft || draft.version !== 'edumind.course-handout.v1'
      || !Array.isArray(draft.core) || !draft.core.length || !Array.isArray(draft.cases)
      || !draft.reflection || !Array.isArray(draft.reading) : draft !== null)) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return result;
}
