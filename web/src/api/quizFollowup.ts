import type { InjectionKey } from 'vue';
import { question as parseQuestion, feedback as parseFeedback, type QuizAnswer, type QuizFeedback, type QuizQuestion, type SubmittedQuiz } from './basicQuiz';
import type { MistakeEntry } from './mistakes';

export type FollowupKind = 'explanation' | 'variant';
export type FollowupIdentity = { owner: string; guest: boolean };
export interface FollowupSource {
  course_id: string;
  course_version: string;
  paper_id: string;
  submission_id: string;
  question_id: string;
  version: number;
}
export interface FollowupContext {
  course?: () => string;
  identity: () => FollowupIdentity | undefined;
  login: () => void;
  invalid?: () => void;
}
export const quizFollowupContext: InjectionKey<FollowupContext> = Symbol('quizFollowup');

type Generation = { generation: number };
type VariantQuestion = QuizQuestion & { kind: 'single' | 'multiple' | 'judge' | 'fill' };
export type FollowupState = Generation & (
  | { state: 'idle' | 'running' | 'unknown'; auto_recovering?: boolean }
  | { state: 'failed'; reason: 'generation' | 'review' | 'authorization' | 'unavailable'; retryable: boolean }
  | { state: 'ready'; text: string }
  | { state: 'ready'; question: VariantQuestion }
  | { state: 'submitted'; feedback: QuizFeedback }
);

export class FollowupError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super('暂时无法读取单题练习。');
  }
}

export function reviewFollowupSource(course: string, review: SubmittedQuiz, question: QuizQuestion): FollowupSource {
  return {
    course_id: course, course_version: review.version, paper_id: review.paper,
    submission_id: review.submission, question_id: question.id, version: question.version,
  };
}

export function mistakeVariantSource(entry: MistakeEntry): FollowupSource | undefined {
  if (entry.origin !== 'original' || !entry.incorrect_count) return;
  const {course_id, course_version, paper_id, submission_id, question_id, version} = entry;
  return {course_id, course_version, paper_id, submission_id, question_id, version};
}

export function followupPath(source: FollowupSource, kind: FollowupKind): string {
  const [course, submission, item] = [source.course_id, source.submission_id, source.question_id].map(encodeURIComponent);
  return '/api/courses/' + course + '/basic-quiz/submissions/' + submission + '/items/' + item + '/' + kind;
}

function record(data: unknown): Record<string, unknown> {
  return data && typeof data === 'object' && !Array.isArray(data) ? data as Record<string, unknown> : {};
}
function text(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim() && [...value].length <= 4000;
}
function count(value: unknown, min: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min;
}
function invalid(): never {
  throw new FollowupError(502, 'INVALID_RESPONSE');
}
function only(value: Record<string, unknown>, keys: string[]) {
  return Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}
function question(value: unknown, original: string): VariantQuestion {
  const raw = record(value);
  const parsed = parseQuestion(value);
  const keys = ['question_id', 'version', 'kind', 'prompt'];
  if (parsed.kind === 'essay' || parsed.id === original || !parsed.prompt.trim()) return invalid();
  if ('options' in parsed) {
    if (!only(raw, [...keys, 'options']) || (parsed.kind === 'judge' && parsed.options.length !== 2)
      || !parsed.options.every(option => text(option.label))
      || !(raw.options as unknown[]).every(option => only(record(option), ['id', 'label']))) return invalid();
  } else if (!only(raw, keys)) return invalid();
  return 'options' in parsed ? parsed : {...parsed, kind: 'fill'};
}

function feedback(value: unknown, original: string): QuizFeedback {
  const row = record(value);
  if (!only(row, ['question', 'result', 'response', 'reference', 'explanation', 'topics', 'dimensions'])) return invalid();
  question(row.question, original);
  const parsed = parseFeedback(value);
  if (parsed.result !== 'correct' && parsed.result !== 'incorrect') return invalid();
  return parsed;
}
function decode(value: unknown, kind: FollowupKind, source: FollowupSource): FollowupState {
  const {auto_recovering, ...data} = record(value);
  if (auto_recovering !== undefined && typeof auto_recovering !== 'boolean') return invalid();
  const {state, generation, reason, retryable} = data;
  if (!count(generation, state === 'idle' ? 0 : 1)) return invalid();
  if (((state === 'idle' && generation === 0) || state === 'running' || state === 'unknown')
    && only(data, ['state', 'generation'])) return {state, generation,
      ...(state === 'running' && auto_recovering === true ? {auto_recovering} : {})};
  if (state === 'failed' && typeof retryable === 'boolean' && only(data, ['state', 'generation', 'reason', 'retryable'])
    && (reason === 'generation' || reason === 'review' || reason === 'authorization' || reason === 'unavailable')) {
    return {state, generation, reason, retryable};
  }
  if (kind === 'explanation' && state === 'ready' && only(data, ['state', 'generation', 'text']) && text(data.text)) {
    return {state, generation, text: data.text};
  }
  if (kind === 'variant') {
    if (state === 'ready' && only(data, ['state', 'generation', 'question'])) {
      return {state, generation, question: question(data.question, source.question_id)};
    }
    if (state === 'submitted' && only(data, ['state', 'generation', 'feedback'])) {
      return {state, generation, feedback: feedback(data.feedback, source.question_id)};
    }
  }
  return invalid();
}

export interface FollowupCommand {
  generation: number;
  key: string;
  answer?: { question_id: string; version: number; value: QuizAnswer['value'] };
}

export async function requestFollowup(
  source: FollowupSource, kind: FollowupKind, signal: AbortSignal,
  write?: { command: FollowupCommand; csrf: string },
): Promise<FollowupState> {
  const command = write?.command;
  const {course_id, course_version, paper_id, version} = source;
  const path = followupPath(source, kind) + (command?.answer ? '/answer' : '');
  const reply = await fetch(path, {
    credentials: 'same-origin', cache: 'no-store', signal,
    ...(write && command && {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': write.csrf, 'Idempotency-Key': command.key},
      body: JSON.stringify({course_id, course_version, paper_id, version, generation: command.generation,
        ...(command.answer && {answer: command.answer})}),
    }),
  });
  const value: unknown = await reply.json().catch(() => null);
  if (!reply.ok) {
    const {code} = record(value);
    throw new FollowupError(reply.status, typeof code === 'string' ? code : '');
  }
  const result = decode(value, kind, source);
  if (!command && reply.status === 200) return result;
  if (command?.answer && reply.status === 200 && result.state === 'submitted' && result.generation === command.generation
    && result.feedback.question.id === command.answer.question_id && result.feedback.question.version === command.answer.version) return result;
  if (command && !command.answer && reply.status === 202 && result.state === 'running'
    && result.generation === command.generation + 1) return result;
  return invalid();
}
