import { readSession, SessionError } from './auth';
import { FreeCourseError } from './freeCourses';
import type { LearningPosition } from './learningOverview';

export type Scope = 'personal' | 'shared';
export type Sort = 'recent' | 'name';
export type State = 'ready' | 'failed' | 'running' | 'queued' | 'unavailable';
export type LibraryQuery = {
  scope: Scope;
  sort: Sort;
  q: string;
  state: State | 'all';
  folder?: string;
};

export type Folder = {
  id: string;
  name: string;
  color: string;
  icon: string | null;
  revision: number;
  course_count: number;
};
type Card = {
  display_title: string;
  cover: { kind: 'default' } | { kind: 'first_scene'; key: string };
};
export type PersonalCourse = Card & {
  course_id: string;
  course_version: string | number | null;
  recent_at: string | null;
  last_studied_at: string | null;
  generated_at: string | null;
  classroom: { state: State; saved_scenes: number | null; planned_scenes: number | null; playable: boolean };
  quiz: { state: 'unavailable' | 'not_started' | 'preparing' | 'unknown' | 'failed' | 'ready' | 'submitted' };
  actions: ('open_course' | 'view_progress' | 'resume_generation' | 'open_practice' | 'rename' | 'move')[];
  position: { locator: LearningPosition; course_version: string; accepted_at: string } | null;
  folder_id: string | null;
  revision: number;
  resume_reason: 'paused' | 'not_safe' | null;
};
export type SharedCourse = Card & {
  release_id: string;
  node_id: string;
  course_version: string;
  approved_at: string;
  actions: ['open_shared'];
};
export type LibraryCourse = PersonalCourse | SharedCourse;

const endpoint = '/api/course-library';
export const localEditions = import.meta.env.DEV && typeof window !== 'undefined'
  && window.location.origin === 'http://127.0.0.1:5218';

function invalid() {
  throw new FreeCourseError(502, 'INVALID_RESPONSE');
}

async function read(path: string, signal: AbortSignal, init: RequestInit = {}) {
  const response = await fetch(endpoint + path, {
    ...init, signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]), credentials: 'same-origin', cache: 'no-store',
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new FreeCourseError(response.status, body?.code);
  return body;
}

export function courseKey(course: LibraryCourse) {
  return 'course_id' in course ? course.course_id : JSON.stringify([course.release_id, course.node_id]);
}

export async function listLibrary(query: LibraryQuery, cursor: string | null, signal: AbortSignal) {
  const params = new URLSearchParams({ scope: query.scope, sort: query.sort });
  if (query.q) params.set('q', query.q);
  if (query.scope === 'personal') {
    params.set('state', query.state);
    if (query.folder) params.set('folder_id', query.folder);
  }
  if (cursor) params.set('cursor', cursor);
  const body = await read('?' + params, signal);
  if (body?.scope !== query.scope || !Array.isArray(body.items)
    || !(body.next_cursor === null || typeof body.next_cursor === 'string' && body.next_cursor && body.next_cursor !== cursor)) {
    invalid();
  }
  const items: LibraryCourse[] = body.items;
  if (localEditions && query.scope === 'shared' && !cursor) {
    const response = await fetch('/api/local-editions', { signal, cache: 'no-store', credentials: 'omit' });
    if (response.ok) {
      const cards: SharedCourse[] = await response.json();
      const term = query.q.trim().toLowerCase();
      items.unshift(...cards.filter(card => card.display_title.toLowerCase().includes(term)));
      if (query.sort === 'name') items.sort((a, b) => a.display_title.localeCompare(b.display_title, 'zh-CN'));
    }
  }
  for (const item of items) {
    if (!item || typeof item.display_title !== 'string' || !Array.isArray(item.actions)) invalid();
    if (query.scope === 'shared') {
      if ('course_id' in item || !item.release_id || !item.node_id || !item.course_version
        || item.actions.length !== 1 || item.actions[0] !== 'open_shared') invalid();
    } else if (!('course_id' in item) || !item.course_id || !item.quiz
      || !['queued', 'running', 'ready', 'failed', 'unavailable'].includes(item.classroom?.state)) invalid();
  }
  return { items, next: body.next_cursor as string | null };
}

export async function readLibraryCourse(courseId: string, signal: AbortSignal): Promise<PersonalCourse> {
  const item = await read('/courses/' + encodeURIComponent(courseId), signal);
  if (item?.course_id !== courseId || !Array.isArray(item.actions) || !item.classroom) invalid();
  return item;
}

export type FolderAppearance = Pick<Folder, 'name' | 'color' | 'icon'>;
export type LibraryEdit =
  | { kind: 'create' }
  | { kind: 'edit' | 'delete'; folder: Folder }
  | { kind: 'rename' | 'move'; course: PersonalCourse };

type WriteScope = { owner: string; signal: AbortSignal };

function validFolder(item: Folder) {
  return item && typeof item.id === 'string' && item.id && typeof item.name === 'string'
    && /^#[0-9a-f]{6}$/.test(item.color) && (item.icon === null || typeof item.icon === 'string')
    && Number.isSafeInteger(item.revision) && item.revision >= 0
    && Number.isSafeInteger(item.course_count) && item.course_count >= 0;
}

export async function listFolders(signal: AbortSignal): Promise<Folder[]> {
  const body = await read('/folders', signal);
  if (!Array.isArray(body?.items) || !body.items.every(validFolder)) invalid();
  return body.items;
}

async function write(
  path: string, scope: WriteScope, method: 'PATCH' | 'POST' | 'DELETE', payload?: object, key?: string,
) {
  const signal = AbortSignal.any([scope.signal, AbortSignal.timeout(15000)]);
  const session = await readSession(signal).catch(failure => {
    if (failure instanceof SessionError) throw new FreeCourseError(failure.status, failure.code);
    throw failure;
  });
  signal.throwIfAborted();
  if (session.owner !== scope.owner || session.guest) throw new FreeCourseError(403, 'IDENTITY_CHANGED');
  const headers: Record<string, string> = { 'X-CSRF-Token': session.csrf };
  if (key) headers['Idempotency-Key'] = key;
  if (payload) headers['Content-Type'] = 'application/json';
  return read(path, signal, { method, headers, body: payload ? JSON.stringify(payload) : undefined });
}

export async function saveFolder(scope: WriteScope, appearance: FolderAppearance, current?: Folder, key?: string) {
  const item = current
    ? await write('/folders/' + encodeURIComponent(current.id), scope, 'PATCH', { ...appearance, revision: current.revision })
    : await write('/folders', scope, 'POST', appearance, key);
  if (!validFolder(item) || current && item.id !== current.id) invalid();
}

export async function removeFolder(scope: WriteScope, current: Folder) {
  const result = await write('/folders/' + encodeURIComponent(current.id) + '?revision=' + current.revision, scope, 'DELETE');
  if (result?.folder_id !== current.id || !Number.isSafeInteger(result.detached_count) || result.detached_count < 0) invalid();
}

export async function saveCourse(
  scope: WriteScope, course: PersonalCourse, changes: { display_title: string } | { folder_id: string | null },
) {
  const result = await write('/courses/' + encodeURIComponent(course.course_id), scope, 'PATCH', { revision: course.revision, ...changes });
  if (result?.course_id !== course.course_id || !Number.isSafeInteger(result.revision)) invalid();
}

export function coverPath(item: LibraryCourse) {
  const cover = item.cover;
  if (cover?.kind !== 'first_scene' || !/^[A-Za-z0-9_-]{1,128}$/.test(cover.key)) return;
  const params = new URLSearchParams({ key: cover.key });
  if ('course_id' in item) return endpoint + '/covers/personal/' + encodeURIComponent(item.course_id) + '?' + params;
  params.set('node', item.node_id);
  return endpoint + '/covers/shared/' + encodeURIComponent(item.release_id) + '?' + params;
}

export async function readCover(path: string, signal: AbortSignal) {
  const response = await fetch(path, {
    credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
  if (response.status !== 200 || response.headers.get('Content-Type')?.split(';')[0] !== 'image/png') return;
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (bytes.length > 512 * 1024) return;
  if ([137, 80, 78, 71, 13, 10, 26, 10].every((byte, index) => bytes[index] === byte)) {
    return new Blob([bytes], { type: 'image/png' });
  }
}
