import { readSession } from './auth';
import { feedback, question, type QuizFeedback, type QuizQuestion } from './basicQuiz';
import { FreeCourseError } from './freeCourses';

export const practiceModes = {
  smart: '智能推荐', weak: '薄弱点练习', challenge: '挑战练习', custom: '自定义练习',
} as const;
export const practiceDimensions = {
  difficulty: ['基础理解', '常规应用', '深入推理'],
  importance: ['拓展', '重点', '核心'],
  novelty: ['课堂同类题', '条件变式', '新情境迁移'],
  breadth: ['单知识点', '多知识点结合', '综合应用'],
} as const;
export const dimensionNames = { difficulty: '难度', importance: '重要度', novelty: '创新度', breadth: '综合度' };
export type PracticeMode = keyof typeof practiceModes;
export type Dimension = keyof typeof practiceDimensions;
export type PracticeCourse = { course_id: string; course_version: string; title: string };
type Topic = { id: string; name: string };
type Snapshot = { exercise_id: string; generation: number; course_version: string };
export type Exercise = Snapshot & (
  | { state: 'running' | 'unknown' | 'abandoned'; auto_recovering?: boolean }
  | { state: 'failed'; retryable: boolean }
  | { state: 'ready'; question: QuizQuestion }
  | { state: 'submitted'; feedback: QuizFeedback; differences: Dimension[] }
);
type Recent = Pick<PracticeCourse, 'course_id' | 'course_version'> & {
  exercise_id: string; mode: PracticeMode; topic_name: string; result: 'correct' | 'incorrect' | 'self'; submitted_at: string;
};
type Settings = { topics: Topic[]; available_modes: PracticeMode[]; generation_available: boolean; active: Exercise | null };
export type PracticeCommand = { path: string; data: object; key: string };

function invalid(): never {
  throw new FreeCourseError(502, 'INVALID_RESPONSE');
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : invalid();
}

function id(value: unknown): string {
  return typeof value === 'string' && /^[A-Za-z0-9_-]{1,80}$/.test(value) ? value : invalid();
}

function text(value: unknown): string {
  return typeof value === 'string' && value.trim() ? value : invalid();
}

function mode(value: unknown): PracticeMode {
  return typeof value === 'string' && Object.hasOwn(practiceModes, value) ? value as PracticeMode : invalid();
}

function list<T>(value: unknown, decode: (entry: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(decode) : invalid();
}

async function request(path: string, signal: AbortSignal, init?: RequestInit) {
  const result = await fetch(path, { credentials: 'same-origin', cache: 'no-store', signal, ...init });
  const raw: unknown = await result.json().catch(() => null);
  if (!result.ok) {
    const code = raw && typeof raw === 'object' && 'code' in raw ? raw.code : undefined;
    throw new FreeCourseError(result.status, typeof code === 'string' ? code : 'UNAVAILABLE');
  }
  return record(raw);
}

export function practicePath(course: string, exercise?: string) {
  const root = '/api/courses/' + encodeURIComponent(course) + '/personalized-practice';
  return exercise === undefined ? root : root + '/' + encodeURIComponent(exercise);
}

function exercise(value: unknown, expectedId?: string): Exercise {
  const row = record(value);
  const { generation, state } = row;
  if (typeof generation !== 'number' || !Number.isSafeInteger(generation) || generation < 1) return invalid();
  const exercise_id = id(row.exercise_id);
  if (expectedId !== undefined && exercise_id !== expectedId) return invalid();
  const snapshot = { exercise_id, generation, course_version: id(row.course_version) };
  if (state === 'running' || state === 'unknown' || state === 'abandoned') return {
    ...snapshot, state, auto_recovering: state === 'running' && row.auto_recovering === true,
  };
  if (state === 'failed' && typeof row.retryable === 'boolean') return { ...snapshot, state, retryable: row.retryable };
  if (state === 'ready') return { ...snapshot, state, question: question(row.question) };
  if (state === 'submitted') {
    const saved = feedback(row.feedback);
    const differences = list(row.preference_differences, value => {
      if (typeof value !== 'string' || !Object.hasOwn(practiceDimensions, value)) return invalid();
      return value as Dimension;
    });
    return { ...snapshot, state, differences, feedback: saved };
  }
  return invalid();
}

export async function practiceOverview(signal: AbortSignal): Promise<{ courses: PracticeCourse[]; recent: Recent[] }> {
  const value = await request('/api/personalized-practice', signal);
  const courses = list(value.courses, raw => {
    const row = record(raw);
    return { course_id: id(row.course_id), course_version: id(row.course_version), title: text(row.title) };
  });
  const recent = list(value.recent, (raw): Recent => {
    const row = record(raw);
    if (row.result !== 'correct' && row.result !== 'incorrect' && row.result !== 'self') return invalid();
    if (typeof row.submitted_at !== 'string' || !Number.isFinite(Date.parse(row.submitted_at))) return invalid();
    return {
      course_id: id(row.course_id), course_version: id(row.course_version), exercise_id: id(row.exercise_id),
      mode: mode(row.mode), topic_name: text(row.topic_name), result: row.result, submitted_at: row.submitted_at,
    };
  });
  return { courses, recent: recent.slice(0, 5) };
}

export async function practiceSettings(course: PracticeCourse, signal: AbortSignal): Promise<Settings> {
  const row = await request(practicePath(course.course_id) + '?course_version=' + encodeURIComponent(course.course_version), signal);
  if (row.course_id !== course.course_id || row.course_version !== course.course_version
    || typeof row.generation_available !== 'boolean') return invalid();
  const active = row.active === null ? null : exercise(row.active);
  if (active && active.course_version !== course.course_version) return invalid();
  return {
    topics: list(row.topics, raw => {
      const topic = record(raw);
      return { id: id(topic.id), name: text(topic.name) };
    }),
    available_modes: list(row.available_modes, mode),
    generation_available: row.generation_available, active,
  };
}

export async function readExercise(course: string, exerciseId: string, signal: AbortSignal) {
  return exercise(await request(practicePath(course, exerciseId), signal), exerciseId);
}

export async function sendPractice(owner: string, command: PracticeCommand, signal: AbortSignal) {
  const session = await readSession(signal);
  signal.throwIfAborted();
  if (session.owner !== owner || session.guest) throw new FreeCourseError(403, 'LOGIN_REQUIRED');
  const reply = await request(command.path, signal, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf, 'Idempotency-Key': command.key },
    body: JSON.stringify(command.data),
  });
  return typeof reply.exercise_id === 'string' ? id(reply.exercise_id) : null;
}
