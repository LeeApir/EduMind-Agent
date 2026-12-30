import { readSession } from './auth';
import type { QuizAnswer, QuizQuestion } from './basicQuiz';

export const mistakeKinds = {
  single: '单选题',
  multiple: '多选题',
  judge: '判断题',
  fill: '填空题',
  essay: '简答题',
} as const;

export const mistakeDifficulties = ['基础理解', '常规应用', '深入推理'] as const;

export interface MistakeEntry {
  course_id: string;
  course_version: string;
  paper_id: string;
  version: number;
  submission_id: string;
  question_id: string;
  origin: 'original' | 'variant';
  prompt: string;
  kind: keyof typeof mistakeKinds;
  difficulty: typeof mistakeDifficulties[number];
  topics: { id: string; name: string }[];
  incorrect_count: number;
  consolidated: boolean;
  revision: number;
}

export type PersonalMistake = Omit<MistakeEntry, 'origin' | 'paper_id' | 'submission_id'> & {
  origin: 'personalized';
  attempt_id: string;
};
export type MixedMistake = MistakeEntry | PersonalMistake;

export interface MistakeGroup<Entry = MistakeEntry> {
  course_id: string;
  title: string;
  entries: Entry[];
}

export class MistakesReadError extends Error {
  constructor(readonly status: number, readonly code = '') {
    super('无法读取错题本。');
  }
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}

function identifier(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9_-]{1,80}$/.test(value);
}

function label(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim() && [...value].length <= 4000;
}

function count(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}

function difficultyLevel(value: unknown): value is MistakeEntry['difficulty'] {
  return mistakeDifficulties.some(level => level === value);
}

function questionKind(value: unknown): value is MistakeEntry['kind'] {
  return typeof value === 'string' && Object.hasOwn(mistakeKinds, value);
}

function readEntry(value: unknown, course: string): MistakeEntry {
  const entry = readMixedEntry(value, course);
  if (entry.origin === 'personalized') throw new MistakesReadError(502);
  return entry;
}

function readMixedEntry(value: unknown, course: string): MixedMistake {
  const {
    course_id, course_version, paper_id, version, submission_id, question_id, attempt_id,
    origin, prompt, kind, difficulty, topics, incorrect_count, consolidated, revision,
  } = record(value);
  if (course_id !== course || !identifier(course_version) || !identifier(question_id)
    || !count(version, 1) || !label(prompt) || !questionKind(kind) || !difficultyLevel(difficulty)
    || !Array.isArray(topics) || !count(incorrect_count, 0)
    || typeof consolidated !== 'boolean' || !count(revision, 1)) throw new MistakesReadError(502);
  const fields = {
    course_id, course_version, version, question_id,
    prompt, kind, difficulty, incorrect_count, consolidated, revision,
    topics: topics.map((raw: unknown) => {
      const { id, name } = record(raw);
      if (!identifier(id) || !label(name)) throw new MistakesReadError(502);
      return { id, name };
    }),
  };
  if (origin === 'personalized' && typeof attempt_id === 'string'
    && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(attempt_id)
    && paper_id === undefined && submission_id === undefined) return { ...fields, origin, attempt_id };
  if ((origin === 'original' || origin === 'variant') && identifier(paper_id) && identifier(submission_id)) {
    return { ...fields, origin, paper_id, submission_id };
  }
  throw new MistakesReadError(502);
}

async function request(path: string, signal: AbortSignal, init?: RequestInit) {
  const response = await fetch(path, { credentials: 'same-origin', cache: 'no-store', signal, ...init });
  const body = record(await response.json().catch(() => null));
  if (!response.ok) throw new MistakesReadError(response.status, typeof body.code === 'string' ? body.code : '');
  return body;
}

export function readMistakes(consolidated: boolean | undefined, signal: AbortSignal): Promise<MistakeGroup[]>;
export function readMistakes(consolidated: boolean | undefined, signal: AbortSignal, mixed: boolean): Promise<MistakeGroup<MixedMistake>[]>;
export async function readMistakes(consolidated: boolean | undefined, signal: AbortSignal, mixed = false) {
  const query = new URLSearchParams();
  if (consolidated !== undefined) query.set('consolidated', String(consolidated));
  if (mixed) query.set('view', 'mixed');
  const { groups, view } = await request('/api/mistakes' + (query.size ? '?' + query : ''), signal);
  if (!Array.isArray(groups) || (mixed && view !== 'mixed')) throw new MistakesReadError(502);
  const decode = mixed ? readMixedEntry : readEntry;
  return groups.map((raw: unknown) => {
    const { course_id, title, entries } = record(raw);
    if (!identifier(course_id) || !label(title) || !Array.isArray(entries) || !entries.length) {
      throw new MistakesReadError(502);
    }
    return { course_id, title, entries: entries.map((entry: unknown) => decode(entry, course_id)) };
  });
}

type Source = Pick<MistakeEntry, 'course_id' | 'course_version' | 'paper_id' | 'version'>;
export type MistakeBookmarkSource = Source & Pick<MistakeEntry, 'submission_id' | 'question_id'>;
type Attempt = {
  source: 'after_class' | 'variant' | 'personalized' | 'redo';
  at: string;
  question: QuizQuestion;
  result: 'correct' | 'incorrect' | 'self' | 'blank';
  response: QuizAnswer['value'] | null;
  reference: QuizAnswer['value'];
  explanation: string;
};
export type MistakeHistory = { entry: MixedMistake; attempts: Attempt[] };
export type MistakeRedo = { revision: number; question: QuizQuestion };
export type MistakeAction =
  | { kind: 'redo'; revision: number; question: QuizQuestion; value: QuizAnswer['value'] }
  | { kind: 'mark'; revision: number; consolidated: boolean };

function sourceFields(source: Source): Source {
  const { course_id, course_version, paper_id, version } = source;
  return { course_id, course_version, paper_id, version };
}

function entryPath(entry: MixedMistake) {
  if (entry.origin === 'personalized') return '/api/mistakes/personalized/' + entry.attempt_id;
  return '/api/mistakes/' + [entry.submission_id, entry.question_id, entry.origin].map(encodeURIComponent).join('/');
}

function sameEntry(value: MistakeEntry, source: MistakeBookmarkSource, origin: MistakeEntry['origin']) {
  return value.course_id === source.course_id && value.course_version === source.course_version
    && value.paper_id === source.paper_id && value.version === source.version
    && value.submission_id === source.submission_id && value.question_id === source.question_id
    && value.origin === origin;
}

function sameMixedEntry(value: MixedMistake, expected: MixedMistake) {
  if (expected.origin !== 'personalized') {
    return value.origin !== 'personalized' && sameEntry(value, expected, expected.origin);
  }
  return value.origin === 'personalized' && value.attempt_id === expected.attempt_id
    && value.course_id === expected.course_id && value.course_version === expected.course_version
    && value.question_id === expected.question_id && value.version === expected.version;
}

function readQuestion(value: unknown): QuizQuestion {
  const { question_id: id, version, kind, prompt, options } = record(value);
  if (!identifier(id) || !count(version, 1) || !questionKind(kind) || !label(prompt)) throw new MistakesReadError(502);
  if (kind === 'fill' || kind === 'essay') return { id, version, kind, prompt };
  if (!Array.isArray(options) || !options.length) throw new MistakesReadError(502);
  return {
    id, version, kind, prompt,
    options: options.map((raw: unknown) => {
      const { id, label: text } = record(raw);
      if (!identifier(id) || !label(text)) throw new MistakesReadError(502);
      return { id, label: text };
    }),
  };
}

function readAnswer(value: unknown, question: QuizQuestion): QuizAnswer['value'] {
  if (!('options' in question) && label(value)) return value;
  if ('options' in question && Array.isArray(value) && value.length
    && (question.kind === 'multiple' || value.length === 1)
    && value.every(id => question.options.some(option => option.id === id))) return value as string[];
  throw new MistakesReadError(502);
}

function readHistory(body: Record<string, unknown>, expected: MixedMistake): MistakeHistory {
  const entry = readMixedEntry(body.entry, expected.course_id);
  if (!sameMixedEntry(entry, expected) || !Array.isArray(body.attempts) || !body.attempts.length) {
    throw new MistakesReadError(502);
  }
  const attempts = body.attempts.map((raw: unknown, index: number): Attempt => {
    const { source, at, feedback } = record(raw);
    const expectedSource = index ? 'redo' : entry.origin === 'original' ? 'after_class' : entry.origin;
    if (source !== expectedSource || typeof at !== 'string' || !Number.isFinite(Date.parse(at))) {
      throw new MistakesReadError(502);
    }
    const data = record(feedback);
    const { result, explanation } = data;
    const question = readQuestion(data.question);
    if (!label(explanation) || question.kind !== entry.kind
      || (entry.origin !== 'variant' && (question.id !== entry.question_id || question.version !== entry.version))
      || (result !== 'correct' && result !== 'incorrect' && result !== 'self' && result !== 'blank')) {
      throw new MistakesReadError(502);
    }
    return {
      source: expectedSource, at, question, result, explanation,
      response: data.response === null ? null : readAnswer(data.response, question),
      reference: readAnswer(data.reference, question),
    };
  });
  if (attempts.some(({ question }, index) =>
    question.id !== attempts[0]!.question.id || question.version !== attempts[0]!.question.version
    || (index > 0 && Date.parse(attempts[index - 1]!.at) > Date.parse(attempts[index]!.at)))) {
    throw new MistakesReadError(502);
  }
  return { entry, attempts };
}

export async function readMistakeHistory(entry: MixedMistake, signal: AbortSignal) {
  return readHistory(await request(entryPath(entry), signal), entry);
}

export async function readMistakeRedo(history: MistakeHistory, signal: AbortSignal): Promise<MistakeRedo> {
  const { revision, question: raw } = await request(entryPath(history.entry) + '/redo', signal);
  const question = readQuestion(raw);
  const original = history.attempts[0]!.question;
  if (!count(revision, 1) || question.id !== original.id || question.version !== original.version
    || question.kind !== original.kind) throw new MistakesReadError(502);
  return { revision, question };
}

async function write(path: string, body: object, owner: string, key: string, signal: AbortSignal) {
  const identity = await readSession(signal);
  signal.throwIfAborted();
  if (identity.guest || identity.owner !== owner) throw new MistakesReadError(403);
  return request(path, signal, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': identity.csrf, 'Idempotency-Key': key },
    body: JSON.stringify(body),
  });
}

export async function writeMistake(entry: MixedMistake, action: MistakeAction, owner: string, key: string, signal: AbortSignal) {
  const { course_id, course_version, question_id, version } = entry;
  const binding = entry.origin === 'personalized'
    ? { course_id, course_version, question_id, version }
    : sourceFields(entry);
  const body = { ...binding, revision: action.revision };
  if (action.kind === 'redo') {
    const answer = { question_id: action.question.id, version: action.question.version, value: action.value };
    const result = await write(entryPath(entry) + '/redo', { ...body, answer }, owner, key, signal);
    const history = readHistory(result, entry);
    if (history.entry.revision !== action.revision + 1 || history.attempts.at(-1)?.source !== 'redo') {
      throw new MistakesReadError(502);
    }
    return { kind: action.kind, history } as const;
  }
  const result = await write(entryPath(entry) + '/mark', { ...body, consolidated: action.consolidated }, owner, key, signal);
  const updated = readMixedEntry(result, entry.course_id);
  if (!sameMixedEntry(updated, entry) || updated.consolidated !== action.consolidated
    || (updated.revision !== action.revision && updated.revision !== action.revision + 1)) {
    throw new MistakesReadError(502);
  }
  return { kind: action.kind, entry: updated } as const;
}

export async function bookmarkMistake(source: MistakeBookmarkSource, owner: string, key: string, signal: AbortSignal) {
  const [course, submission, question] = [source.course_id, source.submission_id, source.question_id].map(encodeURIComponent);
  const result = await write('/api/courses/' + course + '/basic-quiz/submissions/' + submission + '/items/' + question + '/bookmark',
    sourceFields(source), owner, key, signal);
  const entry = readEntry(result, source.course_id);
  if (!sameEntry(entry, source, 'original') || entry.kind !== 'essay') throw new MistakesReadError(502);
  return entry;
}
