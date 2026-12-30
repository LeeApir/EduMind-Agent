import { FreeCourseError } from './freeCourses';

type PreparationStage = 'topics' | 'questions' | 'review';
type Result = 'correct' | 'incorrect' | 'self' | 'blank';
const dimensions = ['difficulty', 'importance', 'novelty', 'breadth'] as const;
type Dimension = typeof dimensions[number];
export type QuizFeedback = {
  question: QuizQuestion;
  result: Result;
  response: QuizAnswer['value'] | null;
  reference: QuizAnswer['value'];
  explanation: string;
  topics: { id: string; name: string; scene: string; chapter: string | null }[];
  dimensions: Record<Dimension, string>;
};
export type SubmittedQuiz = Snapshot & {
  state: 'submitted'; paper: string; submission: string; results: Result[]; items: QuizFeedback[];
};
type Option = { id: string; label: string };
type Snapshot = { version: string; generation: number };
export type QuizQuestion = { id: string; version: number; prompt: string } & (
  | { kind: 'single' | 'multiple' | 'judge'; options: Option[] }
  | { kind: 'fill' | 'essay' }
);
export type QuizAnswer = { id: string; value: string | string[] };
export type QuizDraft = { revision: number; focus: string | null; answers: QuizAnswer[] };
export type ReadyQuiz = Snapshot & {
  state: 'ready'; paper: string; questions: QuizQuestion[];
  draft: QuizDraft;
};
export type PreparationAction = Snapshot & { state: 'not_started' | 'failed'; retryable: boolean };
export type PreparingQuiz = Snapshot & { state: 'preparing'; auto_recovering?: boolean; stage: PreparationStage };
export type QuizStatus =
  | { state: 'incomplete' | 'unavailable' }
  | PreparationAction
  | PreparingQuiz
  | (Snapshot & { state: 'unknown' })
  | ReadyQuiz
  | SubmittedQuiz;

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function identifier(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9_-]{1,80}$/.test(value);
}

function numberAtLeast(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}

function quizText(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && [...value].length <= 4000;
}

function invalid(): never {
  throw new FreeCourseError(502, 'INVALID_RESPONSE');
}

export function question(value: unknown): QuizQuestion {
  const { question_id: id, version, prompt, kind, options } = record(value);
  if (!identifier(id) || !numberAtLeast(version, 1) || !quizText(prompt)) return invalid();
  if (kind === 'fill' || kind === 'essay') return { id, version, prompt, kind };
  if (kind !== 'single' && kind !== 'multiple' && kind !== 'judge') return invalid();
  if (!Array.isArray(options) || options.length < 2 || options.length > (kind === 'judge' ? 2 : 32)) return invalid();
  const parsed = options.map((item: unknown) => {
    const { id, label } = record(item);
    if (!identifier(id) || !quizText(label)) return invalid();
    return { id, label };
  });
  if (new Set(parsed.map(option => option.id)).size !== parsed.length) return invalid();
  return { id, version, prompt, kind, options: parsed };
}

function savedAnswer(value: unknown, questions: Map<string, QuizQuestion>): QuizAnswer {
  const { question_id: id, version, value: answer } = record(value);
  if (!identifier(id)) return invalid();
  const item = questions.get(id);
  if (!item || version !== item.version) return invalid();
  if (!('options' in item)) {
    if (!quizText(answer) || !answer.trim()) return invalid();
    return { id, value: answer };
  }
  const allowed = new Set(item.options.map(option => option.id));
  if (!Array.isArray(answer) || !answer.length || (item.kind !== 'multiple' && answer.length !== 1)
    || new Set(answer).size !== answer.length || !answer.every(option => allowed.has(option))) return invalid();
  return { id, value: [...answer] };
}

export function feedback(value: unknown): QuizFeedback {
  const row = record(value);
  const item = question(row.question);
  const { result, explanation } = row;
  if ((result !== 'correct' && result !== 'incorrect' && result !== 'self' && result !== 'blank')
    || !quizText(explanation) || (row.response === null) !== (result === 'blank')) return invalid();
  const answer = (value: unknown) => savedAnswer(
    { question_id: item.id, version: item.version, value }, new Map([[item.id, item]]),
  ).value;
  if (!Array.isArray(row.topics) || !row.topics.length || row.topics.length > 32) return invalid();
  const topics = row.topics.map((raw: unknown) => {
    const { id, name, scene, chapter } = record(raw);
    if (!identifier(id) || !quizText(name) || !identifier(scene)
      || (chapter !== null && !identifier(chapter))) return invalid();
    return { id, name, scene, chapter };
  });
  const details = record(row.dimensions);
  const [difficulty, importance, novelty, breadth] = dimensions.map(key => details[key]);
  if (!quizText(difficulty) || !quizText(importance) || !quizText(novelty) || !quizText(breadth)) return invalid();
  return {
    question: item, result, response: row.response === null ? null : answer(row.response),
    reference: answer(row.reference), explanation, topics,
    dimensions: { difficulty, importance, novelty, breadth },
  };
}

function draft(value: unknown, questions: QuizQuestion[]): QuizDraft {
  const byId = new Map(questions.map(item => [item.id, item]));
  const { revision, focus, answers } = record(value);
  if (byId.size !== questions.length || !numberAtLeast(revision, 0)
    || (focus !== null && (!identifier(focus) || !byId.has(focus)))
    || !Array.isArray(answers) || answers.length > questions.length) return invalid();
  const saved = answers.map(item => savedAnswer(item, byId));
  if (new Set(saved.map(item => item.id)).size !== saved.length) return invalid();
  return { revision, focus, answers: saved };
}

function decode(body: Record<string, unknown>, course: string): QuizStatus {
  if (body.course_id !== course) return invalid();
  const { state, course_version: version, generation } = body;
  if (state === 'incomplete' && version === null) return { state };
  if (state === 'unavailable' && (version === null || identifier(version))) return { state };
  if (!identifier(version) || !numberAtLeast(generation, state === 'not_started' ? 0 : 1)) return invalid();
  const snapshot = { version, generation };
  if (state === 'not_started' && generation === 0 && body.retryable === true) return { state, ...snapshot, retryable: true };
  if (state === 'failed' && typeof body.retryable === 'boolean') return { state, ...snapshot, retryable: body.retryable };
  if (state === 'unknown') return { state, ...snapshot };
  if (state === 'preparing') {
    const { stage } = body;
    if (stage === 'topics' || stage === 'questions' || stage === 'review') return { state, ...snapshot, stage, auto_recovering: body.auto_recovering === true };
  }
  if (state === 'ready' && identifier(body.paper_id) && Array.isArray(body.questions)
    && body.questions.length && body.questions.length <= 32) {
    const questions = body.questions.map(question);
    return { state, ...snapshot, paper: body.paper_id, questions, draft: draft(body.draft, questions) };
  }
  if (state === 'submitted' && identifier(body.paper_id) && identifier(body.submission_id)
    && Array.isArray(body.items) && body.items.length && body.items.length <= 32) {
    const items = body.items.map(feedback);
    if (new Set(items.map(item => item.question.id)).size !== items.length) return invalid();
    return { state, ...snapshot, paper: body.paper_id, submission: body.submission_id,
      results: items.map(item => item.result), items };
  }
  return invalid();
}

async function request(course: string, signal: AbortSignal, command?: { action: PreparationAction; csrf: string; key: string }) {
  const path = '/api/courses/' + encodeURIComponent(course) + '/basic-quiz';
  const response = await fetch(path + (command ? '/prepare' : ''), {
    credentials: 'same-origin', cache: 'no-store', signal,
    ...(command && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': command.csrf, 'Idempotency-Key': command.key },
      body: JSON.stringify({ course_id: course, course_version: command.action.version, generation: command.action.generation }),
    }),
  });
  const value = decode(record(await readJson(response)), course);
  if (command && (response.status !== 202 || value.state !== 'preparing'
    || value.version !== command.action.version || value.generation !== command.action.generation + 1)) return invalid();
  return value;
}

export function readBasicQuiz(course: string, signal: AbortSignal): Promise<QuizStatus> {
  return request(course, signal);
}

export function prepareBasicQuiz(course: string, action: PreparationAction, csrf: string, key: string, signal: AbortSignal) {
  return request(course, signal, { action, csrf, key });
}

async function readJson(response: Response): Promise<unknown> {
  if (!response.ok) {
    const { code } = record(await response.json().catch(() => null));
    throw new FreeCourseError(response.status, typeof code === 'string' ? code : 'QUIZ_REQUEST_FAILED');
  }
  return response.json();
}

export function quizDraftContent(value: Pick<QuizDraft, 'focus' | 'answers'>, quiz: ReadyQuiz) {
  const saved = new Map(value.answers.map(answer => [answer.id, answer.value]));
  return {
    focus: value.focus,
    answers: quiz.questions.flatMap(item => {
      const answer = saved.get(item.id);
      if (answer === undefined || (typeof answer === 'string' ? !answer.trim() : !answer.length)) return [];
      return [{ question_id: item.id, version: item.version, value: typeof answer === 'string' ? answer : [...answer].sort() }];
    }),
  };
}

export async function saveBasicQuizDraft(
  course: string, quiz: ReadyQuiz, value: QuizDraft, csrf: string, key: string, signal: AbortSignal,
): Promise<QuizDraft> {
  const content = quizDraftContent(value, quiz);
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/basic-quiz/draft', {
    method: 'PUT', credentials: 'same-origin', cache: 'no-store', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'Idempotency-Key': key },
    body: JSON.stringify({ course_id: course, course_version: quiz.version, paper_id: quiz.paper,
      revision: value.revision, ...content }),
  });
  const saved = draft(await readJson(response), quiz.questions);
  if (response.status !== 200 || saved.revision !== value.revision + 1
    || JSON.stringify(quizDraftContent(saved, quiz)) !== JSON.stringify(content)) return invalid();
  return saved;
}

export function isReviewFor(value: QuizStatus, quiz: ReadyQuiz): value is SubmittedQuiz {
  return value.state === 'submitted' && value.version === quiz.version && value.generation === quiz.generation
    && value.paper === quiz.paper && value.items.length === quiz.questions.length
    && value.items.every((item, index) => JSON.stringify(item.question) === JSON.stringify(quiz.questions[index]));
}

export async function submitBasicQuiz(
  course: string, quiz: ReadyQuiz, revision: number, confirmBlanks: boolean, csrf: string, key: string, signal: AbortSignal,
): Promise<SubmittedQuiz> {
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/basic-quiz/submissions', {
    method: 'POST', credentials: 'same-origin', cache: 'no-store', signal,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'Idempotency-Key': key },
    body: JSON.stringify({ course_id: course, course_version: quiz.version, paper_id: quiz.paper, revision,
      confirm_blanks: confirmBlanks }),
  });
  const value = decode(record(await readJson(response)), course);
  if (response.status !== 200 || !isReviewFor(value, quiz)) return invalid();
  return value;
}

export async function readQuizReview(course: string, submission: string, signal: AbortSignal): Promise<SubmittedQuiz> {
  if (!identifier(submission)) return invalid();
  const path = '/api/courses/' + encodeURIComponent(course) + '/basic-quiz/submissions/' + encodeURIComponent(submission);
  const response = await fetch(path, { credentials: 'same-origin', cache: 'no-store', signal });
  const value = decode(record(await readJson(response)), course);
  if (response.status !== 200 || value.state !== 'submitted' || value.submission !== submission) return invalid();
  return value;
}
