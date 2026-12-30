import type { LocationQuery, LocationQueryRaw } from 'vue-router';
import type { HistoryTarget } from '../api/activityHistory';
import { readQuizReview } from '../api/basicQuiz';
import { readAnalysisAttempt, type AttemptRef } from '../api/courseAnalysis';
import { FreeCourseError } from '../api/freeCourses';
import type { LearningPosition } from '../api/learningOverview';

export type MaterialCue = { version: string; locator: LearningPosition };
export type SharedCue = { release: string; version?: string; anchor?: string };

export function resumeQuery(version: string, locator: LearningPosition): LocationQueryRaw {
  return locator.kind === 'classroom'
    ? { course_version: version, scene: locator.scene, speech: locator.speech_id,
      ms: locator.speech_elapsed_ms }
    : { course_version: version, anchor: locator.anchor, offset: locator.offset };
}

function coordinate(value: unknown, max: number) {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return undefined;
  const number = Number(value);
  return number <= max ? number : undefined;
}

function identifier(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 160;
}

export function materialCue(query: LocationQuery, view: string): MaterialCue | undefined {
  const version = query.course_version;
  if (typeof version !== 'string' || !/^[a-f0-9]{64}$/.test(version)) return;
  if (view === 'classroom' && identifier(query.scene)) {
    const speech = identifier(query.speech) ? query.speech : undefined;
    return { version, locator: { kind: 'classroom', scene: query.scene, speech_id: speech,
      speech_elapsed_ms: speech ? coordinate(query.ms, 3_600_000) : undefined } };
  }
  if (view === 'reading' && identifier(query.anchor)) {
    return { version, locator: { kind: 'handout', anchor: query.anchor, offset: coordinate(query.offset, 100_000) } };
  }
}

export async function readMaterialVersion(course: string, kind: LearningPosition['kind'], signal: AbortSignal) {
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/learning-position?kind=' + kind,
    { credentials: 'same-origin', cache: 'no-store', signal });
  if (!response.ok) throw new FreeCourseError(response.status, 'POSITION_READ_FAILED');
  const value = await response.json();
  if (value?.course_id !== course || typeof value.course_version !== 'string') {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return value.course_version as string;
}

export async function reviewTarget(target: HistoryTarget, signal: AbortSignal) {
  const { locator, courseId, courseVersion } = target;
  if (locator.kind === 'classroom' || locator.kind === 'handout') return;
  if (locator.kind === 'quiz_review') {
    const review = await readQuizReview(courseId, locator.submission_id, signal);
    if (review.version !== courseVersion || !review.items.some(item => item.question.id === locator.question_id)) return;
    return { view: 'practice' as const, query: { submission: locator.submission_id, question: locator.question_id } };
  }
  const source: AttemptRef['source'] = locator.kind === 'personalized' ? 'personalized'
    : locator.kind === 'mistake_history' ? locator.source : 'redo';
  const reference = { course_id: courseId, course_version: courseVersion, source, attempt_id: locator.attempt_id };
  const result = await readAnalysisAttempt(reference, signal);
  if (!result.saved) return;
  return { view: 'analysis' as const, query: {
    record_source: source, record_attempt: locator.attempt_id, course_version: courseVersion,
  } };
}
