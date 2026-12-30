import { outcomes, sources, type AttemptRef, type QuizRecord } from './courseAnalysis';
import { FreeCourseError } from './freeCourses';

export const abilities = {
  concept_understanding: '概念理解',
  logical_reasoning: '逻辑推理',
  error_diagnosis: '错误诊断',
  process_tracking: '过程追踪',
  integrated_application: '综合应用',
  knowledge_transfer: '知识迁移',
} as const;
export const behaviors = {
  independent: { label: '首次独立作答', unit: '道' },
  hint: { label: '使用提示', unit: '次' },
  redo: { label: '重做错题', unit: '道' },
  topics: { label: '涉及知识点', unit: '个' },
} as const;
export type Behavior = keyof typeof behaviors;
export type ProfileAttempt = {
  ref: AttemptRef; position: number; result: keyof typeof outcomes | null; submitted_at: string;
};
export type Axis = {
  ability: keyof typeof abilities; correct_count: number; evidence_count: number;
  plot_value: number | null; attempts: ProfileAttempt[];
};
type Paragraph = { text: string; refs: AttemptRef[]; positions: number[] };
export type Evaluation = {
  state: 'waiting_for_evidence' | 'not_generated' | 'generating' | 'unknown' | 'ready' | 'failed' | 'unavailable';
  is_stale: boolean;
  result: {
    id: string; as_of: string; snapshot_ref: string;
    summary: Paragraph[]; strengths: Paragraph[]; next_steps: Paragraph[];
  } | null;
};

export type LearningProfile = {
  evaluation: Evaluation;
  course_id: string; course_version: string; state: 'before_first_quiz' | 'ready';
  practice_entry: 'practice' | 'my_learning';
  quiz: QuizRecord | null;
  dimensions: Axis[];
  behaviors: Record<Behavior, { state: 'ready' | 'unavailable'; count: number | null }>;
};
export type TopicBasis = { topic_id: string; name: string };
export type BehaviorBasis = TopicBasis | (ProfileAttempt & { role: 'counted' | 'assisted' | 'redo' });
export type BehaviorPage = { items: BehaviorBasis[]; next_cursor: string | null };

function invalid(): never {
  throw new FreeCourseError(502, 'INVALID_RESPONSE');
}

function count(value: number) {
  return Number.isSafeInteger(value) && value >= 0;
}

function attempt(item: ProfileAttempt, course: string, version: string) {
  return item?.ref?.course_id === course && item.ref.course_version === version
    && Object.hasOwn(sources, item.ref.source) && typeof item.ref.attempt_id === 'string'
    && item.ref.attempt_id.length > 0 && count(item.position) && item.position > 0
    && Number.isFinite(Date.parse(item.submitted_at))
    && (item.result === null || Object.hasOwn(outcomes, item.result));
}

async function read(course: string, version: string, suffix: string, signal: AbortSignal) {
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/learning-profile' + suffix, {
    credentials: 'same-origin', cache: 'no-store', signal,
  });
  if (!response.ok) throw new FreeCourseError(response.status, 'PROFILE_READ_FAILED');
  const body = await response.json();
  if (body?.course_id === course && body.course_version !== version) {
    throw new FreeCourseError(409, 'STALE_VERSION');
  }
  if (body?.course_id !== course) invalid();
  return body;
}

function evaluation(value: Evaluation, course: string, version: string): Evaluation {
  const unavailable: Evaluation = { state: 'unavailable', result: null, is_stale: false };
  if (!value || !['waiting_for_evidence', 'not_generated', 'generating', 'unknown', 'ready',
    'failed', 'unavailable'].includes(value.state) || typeof value.is_stale !== 'boolean') return unavailable;
  const result = value.result;
  if (result === null) return value.state === 'ready' || value.is_stale ? unavailable : value;
  if (!result || !result.id || !result.snapshot_ref || !Number.isFinite(Date.parse(result.as_of))
    || !result.summary?.length || ![result.summary, result.strengths, result.next_steps].every(group =>
      Array.isArray(group) && group.length <= 2 && group.every(claim =>
        typeof claim?.text === 'string' && claim.text.trim() && Array.isArray(claim.refs)
        && claim.refs.length > 0 && claim.refs.length <= 3 && Array.isArray(claim.positions)
        && claim.positions.length === claim.refs.length && claim.positions.every(p => count(p) && p > 0)
        && claim.refs.every(ref => ref?.course_id === course && ref.course_version === version
          && Object.hasOwn(sources, ref.source) && ref.source !== 'redo'
          && typeof ref.attempt_id === 'string' && ref.attempt_id.length > 0)))) return unavailable;
  return value;
}

export async function readLearningProfile(course: string, version: string, signal: AbortSignal): Promise<LearningProfile> {
  const data: LearningProfile = await read(course, version, '', signal);
  const keys = Object.keys(abilities);
  if (!(data.state === 'ready' || data.state === 'before_first_quiz')
    || !['practice', 'my_learning'].includes(data.practice_entry)
    || (data.state === 'before_first_quiz' ? data.quiz !== null
      : data.quiz?.course_version !== version || data.quiz.version_state !== 'current'
        || typeof data.quiz.submission_id !== 'string' || typeof data.quiz.paper_id !== 'string'
        || (data.quiz.detail_state === 'full'
          ? !data.quiz.counts || ![data.quiz.counts.self, data.quiz.counts.blank,
            data.quiz.counts.objective_answered].every(count)
          : data.quiz.detail_state !== 'summary_only' || data.quiz.counts !== null))
    || !Array.isArray(data.dimensions) || data.dimensions.length !== keys.length
    || !data.dimensions.every((axis, index) => axis?.ability === keys[index]
      && count(axis.correct_count) && count(axis.evidence_count) && axis.evidence_count <= 10
      && Array.isArray(axis.attempts) && axis.attempts.length === axis.evidence_count
      && axis.attempts.every(item => attempt(item, course, version)
        && (item.result === 'correct' || item.result === 'incorrect'))
      && axis.correct_count === axis.attempts.filter(item => item.result === 'correct').length
      && axis.plot_value === (axis.evidence_count ? (axis.correct_count + 1) / (axis.evidence_count + 2) : null))
    || !Object.keys(behaviors).every(key => {
      const metric = data.behaviors?.[key as Behavior];
      return metric?.state === 'ready' ? count(metric.count as number)
        : metric?.state === 'unavailable' && metric.count === null;
    })) invalid();
  return { ...data, evaluation: evaluation(data.evaluation, course, version) };
}

export async function readProfileBehavior(
  item: LearningProfile, kind: Behavior, signal: AbortSignal, cursor?: string,
): Promise<BehaviorPage> {
  const { course_id: course, course_version: version } = item;
  const query = new URLSearchParams({ course_version: version });
  if (cursor) query.set('cursor', cursor);
  const data = await read(course, version, '/behaviors/' + kind + '?' + query, signal);
  if (data.kind !== kind || !Array.isArray(data.items)
    || !(data.next_cursor === null || typeof data.next_cursor === 'string' && data.next_cursor)
    || !data.items.every((row: BehaviorBasis) => row && (kind === 'topics'
      ? 'topic_id' in row && typeof row.topic_id === 'string' && typeof row.name === 'string'
      : 'ref' in row && attempt(row, course, version)
        && row.role === ({ independent: 'counted', hint: 'assisted', redo: 'redo' } as const)[kind]))) invalid();
  return { items: data.items, next_cursor: data.next_cursor };
}
