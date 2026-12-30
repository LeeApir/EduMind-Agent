import { feedback, question } from './basicQuiz';
import { FreeCourseError } from './freeCourses';
import { mistakeKinds } from './mistakes';

export const levels = ['proficient', 'basic', 'initial', 'not_mastered', 'unassessed'] as const;
export type Level = typeof levels[number];
export type TopicSummary = {
  topic_id: string;
  name: string;
  level: Level;
  assessed_target_count: number;
  target_count: number;
  review_suggested: boolean;
};
export function gradedByTopic(topic: TopicSummary): boolean {
  return topic.level !== 'unassessed' && topic.assessed_target_count === 0;
}

export function assessmentCoverage(topic: TopicSummary): string {
  return gradedByTopic(topic) ? '按知识点定级' : `已评 ${topic.assessed_target_count}/${topic.target_count}`;
}

export type Counts = {
  issued_count: number;
  answered_count: number;
  correct: number;
  incorrect: number;
  blank: number;
  self: number;
  objective_answered: number;
  accuracy: number | null;
};
type TypeCounts = { kind: keyof typeof mistakeKinds; counts: Counts };
export type CourseAnalysis = {
  course_id: string;
  course_version: string;
  topics_state: 'preparing' | 'empty' | 'ready';
  distribution: (Record<Level, number> & { total: number }) | null;
  coverage: Pick<TopicSummary, 'assessed_target_count' | 'target_count'> | null;
  topics: TopicSummary[];
  quiz_stats_state: 'ready' | 'no_submission' | 'unavailable';
  question_types: TypeCounts[] | null;
};
export type QuizRecord = {
  submission_id: string;
  paper_id: string;
  course_version: string;
  submitted_at: string;
  version_state: 'current' | 'historical';
  detail_state: 'full' | 'summary_only';
  counts: Counts | null;
};
export type QuizHistory = {
  items: QuizRecord[];
  page: { next_cursor: string | null };
};

function invalid(): never {
  throw new FreeCourseError(502, 'INVALID_RESPONSE');
}

function count(n: number) {
  return Number.isSafeInteger(n) && n >= 0;
}

function validCounts(row: Counts) {
  if (!row || ![row.correct, row.incorrect, row.self, row.blank].every(count)) return false;
  const objective = row.correct + row.incorrect;
  return row.objective_answered === objective && row.answered_count === objective + row.self
    && row.issued_count === row.answered_count + row.blank
    && row.accuracy === (objective ? row.correct / objective : null);
}

async function read(course: string, suffix: string, signal: AbortSignal) {
  const response = await fetch('/api/courses/' + encodeURIComponent(course) + '/analysis' + suffix, {
    credentials: 'same-origin', cache: 'no-store', signal,
  });
  if (!response.ok) throw new FreeCourseError(response.status, 'ANALYSIS_READ_FAILED');
  const body = await response.json();
  if (body?.course_id !== course || typeof body.course_version !== 'string' || !body.course_version) invalid();
  return body;
}

export async function readCourseAnalysis(course: string, signal: AbortSignal): Promise<CourseAnalysis> {
  const data: CourseAnalysis = await read(course, '', signal);
  const { topics, topics_state: state, distribution, coverage, question_types: types, quiz_stats_state: stats } = data;
  if (!Array.isArray(topics) || !['preparing', 'empty', 'ready'].includes(state)
    || !['ready', 'no_submission', 'unavailable'].includes(stats)) invalid();
  if (state === 'preparing') {
    if (distribution !== null || coverage !== null || topics.length) invalid();
  } else {
    if (!distribution || !coverage || distribution.total !== topics.length
      || (state === 'ready') !== Boolean(topics.length)
      || new Set(topics.map(t => t.topic_id)).size !== topics.length
      || !topics.every(t => typeof t.topic_id === 'string' && t.topic_id && typeof t.name === 'string'
        && t.name.trim() && levels.includes(t.level) && typeof t.review_suggested === 'boolean'
        && count(t.assessed_target_count) && count(t.target_count) && t.assessed_target_count <= t.target_count)
      || !levels.every(level => distribution[level] === topics.filter(t => t.level === level).length)
      || coverage.target_count !== topics.reduce((sum, t) => sum + t.target_count, 0)
      || coverage.assessed_target_count !== topics.reduce((sum, t) => sum + t.assessed_target_count, 0)) invalid();
  }
  if (stats === 'unavailable') {
    if (types !== null) invalid();
  } else if (!Array.isArray(types) || types.length !== 5
    || !Object.keys(mistakeKinds).every(kind => types.some(t => t.kind === kind && validCounts(t.counts)))
    || (stats === 'no_submission' && types.some(t => t.counts.issued_count))) invalid();
  return data;
}

export async function readQuizHistory(
  course: string, version: string, signal: AbortSignal, cursor?: string,
): Promise<QuizHistory> {
  const data = await read(course, '/quizzes' + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''), signal);
  const { items, page } = data;
  if (data.course_version !== version || !Array.isArray(items)
    || (page?.next_cursor !== null && (typeof page?.next_cursor !== 'string' || !page.next_cursor))
    || !items.every((item: QuizRecord) => typeof item.submission_id === 'string' && item.submission_id
      && typeof item.course_version === 'string' && item.course_version
      && Number.isFinite(Date.parse(item.submitted_at))
      && item.version_state === (item.course_version === version ? 'current' : 'historical')
      && (item.detail_state === 'summary_only' ? item.counts === null
        : item.detail_state === 'full' && item.counts && validCounts(item.counts)))) invalid();
  return { items, page };
}

export const analysisLevels: Record<Level, string> = {
  proficient: '熟练掌握', basic: '基本掌握', initial: '初步掌握',
  not_mastered: '尚未掌握', unassessed: '待评估',
};
export const roles = {
  counted: '首次独立作答', assisted: '提示后作答', redo: '解析后重做',
  equivalent: '等价题', unverified: '依据不足', non_objective: '无客观结果', unattributed: '未归因',
} as const;
export const outcomes = {
  correct: '答对', incorrect: '答错', self: '待自评', blank: '未作答',
} as const;
const sources = {
  basic_quiz: '基础测验', variant: '单题加练', personalized: '个性化练习', redo: '重做',
} as const;
export { sources };
export type AttemptRef = { course_id: string; course_version: string; source: keyof typeof sources; attempt_id: string };
export type RelatedAttempt = {
  ref: AttemptRef; question_id: string; question_version: number; position: number; submitted_at: string;
  result: keyof typeof outcomes; role: keyof typeof roles; counted_target_ids: string[];
};
type Target = {
  target_id: string; level: Level; review_suggested: boolean; correct_streak: number;
  error_streak: number; correct_count: number; evidence_count: number;
};
export type ReviewTarget =
  | { kind: 'classroom'; course_version: string; scene_id: string }
  | { kind: 'handout'; course_version: string; scene_id: string; chapter: string }
  | { kind: 'targeted_practice'; course_version: string; topic_id: string };
export type ReviewKind = ReviewTarget['kind'];
export type TopicDetail = {
  topic: TopicSummary; targets: Target[]; attempts: RelatedAttempt[]; page: QuizHistory['page'];
  links: Partial<Record<ReviewKind, ReviewTarget>>;
};

function validRef(ref: AttemptRef, course: string, version: string) {
  return ref && ref.course_id === course && ref.course_version === version
    && Object.hasOwn(sources, ref.source) && typeof ref.attempt_id === 'string' && ref.attempt_id.length > 0;
}

function validAttempt(item: RelatedAttempt, course: string, version: string): boolean {
  return validRef(item.ref, course, version) && typeof item.question_id === 'string'
    && count(item.question_version) && item.question_version > 0 && count(item.position) && item.position > 0
    && Number.isFinite(Date.parse(item.submitted_at)) && Object.hasOwn(outcomes, item.result)
    && Object.hasOwn(roles, item.role) && Array.isArray(item.counted_target_ids);
}

function reviewTargets(raw: unknown, version: string, topic?: string): TopicDetail['links'] {
  if (!Array.isArray(raw)) return invalid();
  const links: TopicDetail['links'] = {};
  for (const link of raw) {
    if (link.state !== 'ready' || link.target?.course_version !== version) continue;
    const { scene_id, chapter, topic_id } = link.target;
    if (link.kind === 'classroom' && typeof scene_id === 'string' && scene_id) {
      links.classroom = { kind: 'classroom', course_version: version, scene_id };
    } else if (link.kind === 'handout' && typeof scene_id === 'string' && /^ch[1-9][0-9]*$/.test(chapter)) {
      links.handout = { kind: 'handout', course_version: version, scene_id, chapter };
    } else if (link.kind === 'targeted_practice' && topic_id === topic) {
      links.targeted_practice = { kind: 'targeted_practice', course_version: version, topic_id };
    }
  }
  return links;
}

export async function readAnalysisTopic(
  course: string, version: string, topic: string, signal: AbortSignal, cursor?: string,
): Promise<TopicDetail> {
  const query = new URLSearchParams({ course_version: version });
  if (cursor) query.set('cursor', cursor);
  const data = await read(course, '/topics/' + encodeURIComponent(topic) + '?' + query, signal);
  if (data.course_version !== version || data.topic?.topic_id !== topic
    || typeof data.topic.name !== 'string' || !levels.includes(data.topic.level)
    || !Array.isArray(data.targets) || !data.targets.every((t: Target) => typeof t.target_id === 'string'
      && levels.includes(t.level) && typeof t.review_suggested === 'boolean'
      && [t.correct_streak, t.error_streak, t.correct_count, t.evidence_count].every(count)
      && t.correct_count <= t.evidence_count)
    || !Array.isArray(data.attempts) || !data.attempts.every((a: RelatedAttempt) => validAttempt(a, course, version))
    || (data.page?.next_cursor !== null && typeof data.page?.next_cursor !== 'string')) invalid();
  return { topic: data.topic, targets: data.targets, attempts: data.attempts, page: data.page,
    links: reviewTargets(data.review_links, version, topic) };
}

export async function readAnalysisQuiz(course: string, record: QuizRecord, signal: AbortSignal) {
  const data = await read(course, '/quizzes?submission_id=' + encodeURIComponent(record.submission_id), signal);
  const entry = data.items?.[0];
  if (data.items?.length !== 1 || entry?.submission_id !== record.submission_id
    || entry.paper_id !== record.paper_id || entry.course_version !== record.course_version
    || !Array.isArray(entry.attempts) || !entry.attempts.every((a: RelatedAttempt) =>
      validAttempt(a, course, record.course_version) && a.ref.source === 'basic_quiz'
      && a.ref.attempt_id === record.submission_id + ':' + a.question_id)) invalid();
  return { record, attempts: entry.attempts as RelatedAttempt[] };
}

export async function readAnalysisAttempt(expected: RelatedAttempt | AttemptRef, signal: AbortSignal) {
  const match = 'ref' in expected ? expected : undefined;
  const ref = 'ref' in expected ? expected.ref : expected;
  const suffix = '/attempts/' + ref.source + '/' + encodeURIComponent(ref.attempt_id)
    + '?' + new URLSearchParams({ course_version: ref.course_version });
  const response = await fetch('/api/courses/' + encodeURIComponent(ref.course_id) + '/analysis' + suffix, {
    credentials: 'same-origin', cache: 'no-store', signal,
  });
  if (!response.ok) throw new FreeCourseError(response.status, 'ANALYSIS_READ_FAILED');
  const data = await response.json();
  const item = question(data.question);
  if (!validAttempt(data, ref.course_id, ref.course_version) || data.ref.source !== ref.source
    || data.ref.attempt_id !== ref.attempt_id
    || (match && (data.result !== match.result || item.id !== match.question_id
      || item.version !== match.question_version))
    || data.question_id !== item.id || data.question_version !== item.version) invalid();
  if (data.detail_state === 'question_only' && data.result === 'blank'
    && data.feedback === undefined && data.original_quiz === null) return { item, position: data.position as number };
  if (data.detail_state !== 'feedback' || data.result === 'blank') return invalid();

  const saved = feedback(data.feedback);
  if (JSON.stringify(saved.question) !== JSON.stringify(item) || saved.result !== data.result) invalid();
  const origin = data.original_quiz;
  const eligible = ref.source === 'basic_quiz' && saved.result === 'incorrect'
    && data.version_state === 'current' && origin?.question_id === item.id
    && typeof origin.submission_id === 'string'
    && ref.attempt_id === origin.submission_id + ':' + item.id;
  const variant = eligible && Array.isArray(data.review_links) && data.review_links.some((link: {
    kind: string; state: string; target: AttemptRef;
  }) => link.kind === 'variant' && link.state === 'ready' && validRef(link.target, ref.course_id, ref.course_version)
    && link.target.source === ref.source && link.target.attempt_id === ref.attempt_id);
  return { item, saved, position: data.position as number, variantSubmission: variant ? origin.submission_id as string : undefined };
}
