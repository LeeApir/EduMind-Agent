import { FreeCourseError } from './freeCourses';
import type { LearningPosition, OverviewRange } from './learningOverview';

export const activityLabels = {
  classroom: '学习课堂', handout: '阅读讲义', quiz: '完成基础测验',
  practice: '完成个性化练习', review: '完成错题巩固',
} as const;
export type ActivityType = keyof typeof activityLabels;
export type HistoryLocator =
  | (LearningPosition & { scene_index?: number; scene_count?: number })
  | { kind: 'quiz_review'; submission_id: string; question_id: string }
  | { kind: 'mistake_history'; submission_id: string; question_id: string; version: number;
      origin: 'original' | 'variant'; source: 'variant' | 'redo'; attempt_id: string }
  | { kind: 'personalized'; exercise_id: string; attempt_id: string }
  | { kind: 'personalized_history'; first_attempt_id: string; attempt_id: string };
export type HistoryTarget = {
  courseId: string;
  courseVersion: string;
  shared: boolean;
  locator: HistoryLocator;
};
export type OpenHistoryTarget = (target: HistoryTarget, signal: AbortSignal) => Promise<boolean>;
export type HistoryItem = {
  activity_id: string;
  course_id: string;
  course_version: string;
  title: string;
  shared: boolean;
  type: ActivityType;
  local_day: string;
  tail_at: string;
  start_at: string;
  atomic_count: number;
  completed_exercises: number;
  reviewed_mistakes: number;
  results?: Partial<Record<'correct' | 'incorrect' | 'self' | 'blank', number>>;
  mode?: string | null;
  locator: HistoryLocator | null;
};
export type HistoryDay = { day: string; items: HistoryItem[] };
export type HistoryPage = { as_of: string; time_zone: string; days: HistoryDay[]; next_cursor: string | null };
export type HistoryFilters = { course: string; type: ActivityType | ''; range: OverviewRange };

const allowedLocator = {
  classroom: ['classroom'], handout: ['handout'], quiz: ['quiz_review'],
  practice: ['personalized'], review: ['mistake_history', 'personalized_history'],
} satisfies Record<ActivityType, string[]>;

function identifier(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 160;
}

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function optionalCount(value: unknown) {
  return value === undefined || count(value);
}

function verifiedLocator(item: HistoryItem): HistoryLocator | null {
  const target = item.locator;
  if (!target || !(allowedLocator[item.type] as string[]).includes(target.kind)) return null;
  switch (target.kind) {
    case 'classroom':
      return identifier(target.scene) && (target.speech_id === undefined || identifier(target.speech_id))
        && optionalCount(target.speech_elapsed_ms)
        && (target.speech_elapsed_ms === undefined || target.speech_id !== undefined)
        && optionalCount(target.scene_index) && optionalCount(target.scene_count) ? target : null;
    case 'handout':
      return identifier(target.anchor) && optionalCount(target.offset) ? target : null;
    case 'quiz_review':
      return identifier(target.submission_id) && identifier(target.question_id) ? target : null;
    case 'mistake_history':
      return identifier(target.submission_id) && identifier(target.question_id)
        && count(target.version) && target.version > 0 && target.attempt_id === item.activity_id
        && (target.origin === 'original' || target.origin === 'variant')
        && (target.source === 'redo' || target.source === 'variant' && target.origin === 'variant') ? target : null;
    case 'personalized':
      return identifier(target.exercise_id) && target.attempt_id === item.activity_id ? target : null;
    case 'personalized_history':
      return identifier(target.first_attempt_id) && target.attempt_id === item.activity_id ? target : null;
  }
}

function validItem(item: HistoryItem, day: string, filters: HistoryFilters) {
  return item && identifier(item.activity_id) && identifier(item.course_id) && identifier(item.course_version)
    && typeof item.title === 'string' && Boolean(item.title.trim()) && typeof item.shared === 'boolean'
    && Object.hasOwn(activityLabels, item.type) && (!filters.type || item.type === filters.type)
    && (!filters.course || item.course_id === filters.course) && item.local_day === day
    && Number.isFinite(Date.parse(item.tail_at)) && Number.isFinite(Date.parse(item.start_at))
    && count(item.atomic_count) && item.atomic_count > 0
    && count(item.completed_exercises) && count(item.reviewed_mistakes)
    && (item.results === undefined || item.results && Object.values(item.results).every(count));
}

export async function readActivityHistory(
  filters: HistoryFilters, timeZone: string, signal: AbortSignal, cursor?: string,
): Promise<HistoryPage> {
  const params = new URLSearchParams({ range: filters.range, time_zone: timeZone });
  if (filters.course) params.set('course_id', filters.course);
  if (filters.type) params.set('type', filters.type);
  if (cursor) params.set('cursor', cursor);
  const response = await fetch('/api/learning-analysis/history?' + params, {
    credentials: 'same-origin', cache: 'no-store', signal,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new FreeCourseError(response.status, error?.code === 'CURSOR_STALE' ? error.code : 'HISTORY_READ_FAILED');
  }
  const body: HistoryPage = await response.json();
  if (!body || body.time_zone !== timeZone || !Number.isFinite(Date.parse(body.as_of))
    || (body.next_cursor !== null
      && !(typeof body.next_cursor === 'string' && body.next_cursor.length > 0 && body.next_cursor.length <= 1024))
    || !Array.isArray(body.days) || !body.days.every(group => group && /^\d{4}-\d{2}-\d{2}$/.test(group.day)
      && Array.isArray(group.items) && group.items.every((item: HistoryItem) => validItem(item, group.day, filters)))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return {
    ...body,
    days: body.days.map(group => ({
      ...group, items: group.items.map(item => ({ ...item, locator: verifiedLocator(item) })),
    })),
  };
}
