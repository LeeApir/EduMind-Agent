import { sources, type AttemptRef } from './courseAnalysis';
import { FreeCourseError } from './freeCourses';
import type { LearningPosition } from './learningOverview';

const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const versionId = /^[a-f0-9]{64}$/;

export function attemptIdMatches(source: AttemptRef['source'], id: string): boolean {
  if (source !== 'basic_quiz') return uuid.test(id);
  const [submission, question, extra] = id.split(':');
  return extra === undefined && uuid.test(submission ?? '') && /^[A-Za-z0-9_-]{1,80}$/.test(question ?? '');
}

type CourseAdviceAction =
  | { kind: 'open_original'; label: string }
  | { kind: 'review_topic' | 'targeted_practice'; topic_id: string; label: string };

export type CourseAdvice = {
  basis: 'reviewed_evaluation' | 'verified_facts';
  evaluation_id: string | null;
  summary: string;
  next_step: CourseAdviceAction | null;
  refs: AttemptRef[];
};

function invalid(): never {
  throw new FreeCourseError(502, 'INVALID_RECOMMENDATION_RESPONSE');
}

function text(value: unknown): value is string {
  return typeof value === 'string' && Boolean(value.trim());
}

export async function readCourseRecommendations(
  course: string, version: string, signal: AbortSignal,
): Promise<{ advice: CourseAdvice | null; extensions: ExtensionCard[] }> {
  if (!versionId.test(version)) return invalid();
  const query = new URLSearchParams({ course_version: version });
  const response = await fetch('/api/courses/' + encodeURIComponent(course)
    + '/analysis/recommendations?' + query, { signal, credentials: 'same-origin', cache: 'no-store' });
  if (!response.ok) throw new FreeCourseError(response.status, 'RECOMMENDATION_READ_FAILED');
  const body = await response.json();
  if (body?.course_id !== course || body.course_version !== version) return invalid();
  if (!Array.isArray(body.extensions) || !body.extensions.every((card: ExtensionCard) =>
    card && extensionKey(card.extension_key) && text(card.title))
    || new Set(body.extensions.map((card: ExtensionCard) => card.extension_key)).size !== body.extensions.length) {
    return invalid();
  }
  const extensions = body.extensions as ExtensionCard[];
  if (body.advice === null) return { advice: null, extensions };
  const advice: CourseAdvice | undefined = body.advice;
  if (!advice || !text(advice.summary) || !Array.isArray(advice.refs) || advice.refs.length > 2) return invalid();
  if (advice.basis === 'reviewed_evaluation') {
    if (!text(advice.evaluation_id) || !advice.refs.length) return invalid();
  } else if (advice.basis !== 'verified_facts' || advice.evaluation_id !== null) return invalid();
  const keys = new Set<string>();
  for (const ref of advice.refs) {
    if (!ref || ref.course_id !== course || ref.course_version !== version || !Object.hasOwn(sources, ref.source)
      || typeof ref.attempt_id !== 'string' || !attemptIdMatches(ref.source, ref.attempt_id)) return invalid();
    keys.add(ref.source + ':' + ref.attempt_id);
  }
  if (keys.size !== advice.refs.length) return invalid();
  if (advice.next_step !== null) {
    const action = advice.next_step;
    if (!action || !text(action.label) || !advice.refs.length
      || (action.kind !== 'open_original' && (
        (action.kind !== 'review_topic' && action.kind !== 'targeted_practice') || !text(action.topic_id)
      ))) return invalid();
  }
  return { advice, extensions };
}

type EvaluationStatus = 'generating' | 'unknown' | 'failed' | 'unavailable';

/** Read status only. The approved recommendation still supplies all visible evidence. */
export async function readCourseEvaluationStatus(
  course: string, version: string, signal: AbortSignal,
): Promise<EvaluationStatus | undefined> {
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/learning-profile', {
    signal, credentials: 'same-origin', cache: 'no-store',
  });
  if (!response.ok) return;
  const body = await response.json();
  if (body?.course_id !== course || body.course_version !== version) return;
  const state = body.evaluation?.state;
  if (state === 'generating' || state === 'unknown' || state === 'failed' || state === 'unavailable') return state;
}

export type ExtensionCard = { extension_key: string; title: string };
export type ExtensionScope = { course: string; version: string; key: string };
type ExtensionTarget = { kind: 'private'; course_id: string; course_version: string }
  | { kind: 'shared'; course_id: string; course_version: string; node_id: string };
type ExtensionDetails = ExtensionCard & { relation: string; outcome: string };
export type ExistingExtension = ExtensionDetails & (
  | { kind: 'open_existing'; target: ExtensionTarget }
  | { kind: 'resume_existing'; target: ExtensionTarget; position: LearningPosition }
);
export type ExtensionChoice = ExistingExtension | ExtensionDetails & (
  | { kind: 'propose_generation'; goal: string }
  | { kind: 'unavailable' }
);

function extensionKey(value: unknown): value is string {
  return typeof value === 'string' && /^[a-z0-9-]{1,80}$/.test(value);
}

function anchor(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 160;
}

function offset(value: unknown, limit: number) {
  return value === undefined || typeof value === 'number' && Number.isInteger(value)
    && value >= 0 && value <= limit;
}

function parsePosition(value: LearningPosition | undefined): LearningPosition {
  if (value?.kind === 'classroom' && anchor(value.scene)
    && (value.speech_id === undefined || anchor(value.speech_id))
    && offset(value.speech_elapsed_ms, 3_600_000)
    && (value.speech_elapsed_ms === undefined || value.speech_id !== undefined)) {
    return { kind: value.kind, scene: value.scene, speech_id: value.speech_id,
      speech_elapsed_ms: value.speech_elapsed_ms };
  }
  if (value?.kind === 'handout' && anchor(value.anchor) && offset(value.offset, 100_000)) {
    return { kind: value.kind, anchor: value.anchor, offset: value.offset };
  }
  return invalid();
}

export async function readExtensionChoice(scope: ExtensionScope, signal: AbortSignal): Promise<ExtensionChoice> {
  if (!uuid.test(scope.course) || !versionId.test(scope.version) || !extensionKey(scope.key)) return invalid();
  const query = new URLSearchParams({ course_version: scope.version });
  const response = await fetch('/api/courses/' + encodeURIComponent(scope.course)
    + '/analysis/extensions/' + encodeURIComponent(scope.key) + '?' + query,
  { signal, credentials: 'same-origin', cache: 'no-store' });
  if (!response.ok) throw new FreeCourseError(response.status, 'EXTENSION_READ_FAILED');
  const body = await response.json();
  if (body?.extension_key !== scope.key || !text(body.title) || !text(body.relation) || !text(body.outcome)) return invalid();
  const details = { extension_key: scope.key, title: body.title, relation: body.relation, outcome: body.outcome };
  if (body.kind === 'unavailable') return { ...details, kind: 'unavailable' };
  if (body.kind === 'propose_generation') {
    if (!text(body.goal) || body.goal.length > 4000) return invalid();
    return { ...details, kind: 'propose_generation', goal: body.goal.trim() };
  }
  const target = body.target;
  if (!target || !uuid.test(target.course_id) || target.course_id === scope.course
    || !versionId.test(target.course_version)) return invalid();
  const binding = { course_id: target.course_id, course_version: target.course_version };
  const resolved: ExtensionTarget = target.kind === 'private' ? { ...binding, kind: 'private' }
    : target.kind === 'shared' && extensionKey(target.node_id) && target.node_id !== 'preset-demo'
      ? { ...binding, kind: 'shared', node_id: target.node_id } : invalid();
  if (body.kind === 'open_existing') return { ...details, kind: 'open_existing', target: resolved };
  if (body.kind !== 'resume_existing') return invalid();
  const position = parsePosition(body.position);
  if (resolved.kind === 'shared' && (position.kind !== 'handout' || position.anchor !== resolved.node_id)) return invalid();
  return { ...details, kind: 'resume_existing', target: resolved, position };
}
