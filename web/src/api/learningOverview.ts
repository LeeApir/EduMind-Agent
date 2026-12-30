import { levels } from './courseAnalysis';
import { FreeCourseError } from './freeCourses';

export const overviewRanges = [
  { value: '7', label: '近 7 天' },
  { value: '30', label: '近 30 天' },
  { value: '90', label: '近 90 天' },
  { value: 'all', label: '全部时间' },
] as const;
export type OverviewRange = typeof overviewRanges[number]['value'];
type Distribution = [number, number, number, number, number];
export type OverviewDay = { day: string; total: number; by_course: Record<string, number> };
export type LearningPosition =
  | { kind: 'classroom'; scene: string; speech_id?: string; speech_elapsed_ms?: number }
  | { kind: 'handout'; anchor: string; offset?: number };
type Position = { locator: LearningPosition; course_version: string; accepted_at: string };
export type OverviewCourse = {
  course_id: string;
  title: string;
  course_version: string;
  action: 'analysis' | 'resume';
  distribution: Distribution | null;
  completed_exercises: number;
  latest_activity: { occurred_at: string; location_status?: 'unavailable' } | null;
  latest_position: Position | null;
};
export type Overview = {
  range: OverviewRange;
  as_of: string;
  time_zone: string;
  range_start: string | null;
  coverage: 'complete_for_enabled_sources' | 'partial';
  totals: { study_days: number; active_courses: number; completed_exercises: number; reviewed_mistakes: number };
  days: OverviewDay[];
  current: { level_order: typeof levels; distribution: Distribution | null };
  courses: OverviewCourse[];
};
export type CourseIntent =
  | { action: 'analysis'; courseId: string }
  | { action: 'resume'; courseId: string; position: Position | null };

function count(value: number) {
  return Number.isSafeInteger(value) && value >= 0;
}

function distribution(value: Distribution | null) {
  return value === null || Array.isArray(value) && value.length === levels.length && value.every(count);
}

function validCourse(course: OverviewCourse) {
  return course && course.course_id && typeof course.title === 'string'
    && typeof course.course_version === 'string'
    && (course.action === 'analysis' || course.action === 'resume' && course.distribution === null)
    && distribution(course.distribution) && count(course.completed_exercises)
    && (course.latest_activity === null || Number.isFinite(Date.parse(course.latest_activity?.occurred_at)))
    && (course.latest_position === null || (
      course.latest_position?.course_version === course.course_version
      && Number.isFinite(Date.parse(course.latest_position.accepted_at))
      && (course.latest_position.locator?.kind === 'classroom'
        && typeof course.latest_position.locator.scene === 'string'
        || course.latest_position.locator?.kind === 'handout'
        && typeof course.latest_position.locator.anchor === 'string')
    ));
}

export async function readLearningOverview(
  range: OverviewRange, timeZone: string, signal: AbortSignal,
): Promise<Overview> {
  const query = new URLSearchParams({ range, time_zone: timeZone });
  const response = await fetch('/api/learning-analysis/overview?' + query, {
    credentials: 'same-origin', cache: 'no-store', signal,
  });
  if (!response.ok) throw new FreeCourseError(response.status, 'OVERVIEW_READ_FAILED');
  const body: Overview = await response.json();
  if (body?.range !== range || body.time_zone !== timeZone || !Number.isFinite(Date.parse(body.as_of))
    || !['complete_for_enabled_sources', 'partial'].includes(body.coverage)
    || !body.totals || ![body.totals.study_days, body.totals.active_courses,
      body.totals.completed_exercises, body.totals.reviewed_mistakes].every(count)
    || !Array.isArray(body.courses) || !body.courses.every(validCourse)
    || !Array.isArray(body.days) || !body.days.every(day => day && /^\d{4}-\d{2}-\d{2}$/.test(day.day)
      && count(day.total) && day.by_course && Object.values(day.by_course).every(count))
    || !Array.isArray(body.current?.level_order) || body.current.level_order.length !== levels.length
    || !levels.every((level, i) => body.current.level_order[i] === level)
    || !distribution(body.current.distribution)) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return body;
}
