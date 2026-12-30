import { readSession } from '../api/auth';
import { readClassroomProgress, requestHandout } from '../api/courseGenerationJobs';
import { readCourse } from '../api/freeCourses';
import { bookmarkIndex } from './bookmark';

type RecordValue = Record<string, unknown>;
type Area = 'local' | 'tab';
type Entry = { kind: 'bookmark' | 'scene' | 'speech' | 'handout' | 'reading'; scene?: string; value: RecordValue };
export type Snapshot = { schema: 1; origin: string; source: string; course: string; tab: string; job: string; entries: Entry[]; missing: string[] };

const uuid = /^[a-f\d]{8}-[a-f\d]{4}-[a-f\d]{4}-[a-f\d]{4}-[a-f\d]{12}$/i;
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length <= 200;
const within = (value: unknown, limit: number): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= limit;
const fields: Record<Entry['kind'], string[]> = {
  bookmark: ['course', 'demo', 'schema', 'version', 'scene', 'sceneVersion', 'edition', 'round', 'cue'],
  scene: ['job', 'scene'], speech: ['id', 'elapsed'], handout: ['anchor', 'offset'],
  reading: ['version', 'scene', 'following', 'scroll', 'visited'],
};
export const label: Record<Entry['kind'], string> = {
  bookmark: '课堂书签', scene: '生成课堂场景', speech: '讲稿位置',
  handout: '生成讲义锚点', reading: '当前标签页讲义位置',
};

function store(area: Area) { return area === 'tab' ? sessionStorage : localStorage; }
function key(snapshot: Snapshot, entry: Pick<Entry, 'kind' | 'scene'>, owner: string): [Area, string] {
  const course = snapshot.course;
  const position = `edumind:classroom:position:${owner}:${course}`;
  switch (entry.kind) {
    case 'bookmark': return ['local', 'edumind:free:classroom-bookmark:' + owner];
    case 'scene': return ['local', position];
    case 'speech': return ['local', position + ':' + snapshot.job + ':speech:' + entry.scene];
    case 'handout': return ['local', position + ':' + snapshot.job + ':reading'];
    case 'reading': return ['tab', `edumind:free:reading:${owner}:${course}`];
  }
}
function valid(snapshot: Snapshot, entry: Entry) {
  const v = entry.value;
  if (!v || !fields[entry.kind] || Object.keys(v).some(k => !fields[entry.kind].includes(k))) return false;
  switch (entry.kind) {
    case 'bookmark': return v.course === snapshot.course && v.demo === undefined
      && (Object.keys(v).length === 1 || (v.schema === 1 && Number.isInteger(v.version)
        && ['scene', 'sceneVersion', 'edition', 'round', 'cue'].every(k => text(v[k]))));
    case 'scene': return uuid.test(snapshot.job) && v.job === snapshot.job && text(v.scene);
    case 'speech': return uuid.test(snapshot.job) && text(entry.scene) && text(v.id) && within(v.elapsed, 86_400_000);
    case 'handout': return uuid.test(snapshot.job) && text(v.anchor) && typeof v.offset === 'number' && v.offset >= -48 && within(Math.abs(v.offset), 1_000_000);
    case 'reading': return Number.isInteger(v.version) && within(v.version, 1_000_000)
      && text(v.scene) && typeof v.following === 'boolean' && within(v.scroll, 1_000_000)
      && Array.isArray(v.visited) && v.visited.length <= 100 && v.visited.every(text);
  }
}
function both(snapshot: Snapshot) {
  if (snapshot?.schema !== 1 || snapshot.origin !== location.origin
      || !uuid.test(snapshot.source) || !uuid.test(snapshot.course) || !uuid.test(snapshot.tab)
      || (snapshot.job && !uuid.test(snapshot.job)) || !Array.isArray(snapshot.entries)
      || snapshot.entries.length > 104 || !Array.isArray(snapshot.missing)
      || snapshot.missing.length > 104 || !snapshot.missing.every(text)
      || !snapshot.entries.every(entry => entry && valid(snapshot, entry))
      || new Set(snapshot.entries.map(entry => key(snapshot, entry, snapshot.source)[1])).size !== snapshot.entries.length)
    throw new Error('快照格式、来源或课程不符。');
}

export function capture(source: string, course: string, job: string, tab: string): Snapshot {
  const snapshot: Snapshot = { schema: 1, source, course, job, tab, origin: location.origin, entries: [], missing: [] };
  both(snapshot);
  const selected: Pick<Entry, 'kind' | 'scene'>[] = [{ kind: 'bookmark' }, { kind: 'reading' }];
  if (job) {
    selected.push({ kind: 'scene' }, { kind: 'handout' });
    try {
      const prefix = `edumind:classroom:position:${source}:${course}:${job}:speech:`;
      const scenes = Object.keys(localStorage).filter(name => name.startsWith(prefix));
      selected.push(...scenes.map(name => ({ kind: 'speech' as const, scene: name.slice(prefix.length) })));
      if (!scenes.length) snapshot.missing.push(label.speech);
    } catch { snapshot.missing.push(label.speech); }
  }
  for (const item of selected) {
    try {
      const [area, name] = key(snapshot, item, source);
      const old = JSON.parse(store(area).getItem(name) ?? 'null');
      if (!old || typeof old !== 'object') throw new Error();
      const value = Object.fromEntries(fields[item.kind].filter(field => Object.hasOwn(old, field))
        .map(field => [field, old[field]]));
      const entry = { ...item, value };
      if (!valid(snapshot, entry)) throw new Error();
      snapshot.entries.push(entry);
    } catch { snapshot.missing.push(label[item.kind]); }
  }
  both(snapshot);
  return snapshot;
}

const encoder = new TextEncoder();
const hex = (data: ArrayBuffer) => [...new Uint8Array(data)].map(n => n.toString(16).padStart(2, '0')).join('');
const bytes = (value: string) => Uint8Array.from(atob(value), c => c.charCodeAt(0));
function encoded(data: Uint8Array) {
  return btoa(Array.from(data, value => String.fromCharCode(value)).join(''));
}
async function encryptionKey(password: string, salt: Uint8Array<ArrayBuffer>) {
  if ([...password].length < 15) throw new Error('请输入至少 15 个字符的快照密码。');
  const material = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: 600_000 },
    material, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
}
export async function encrypt(snapshot: Snapshot, password: string) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, await encryptionKey(password, salt),
    encoder.encode(JSON.stringify(snapshot)));
  return JSON.stringify({ schema: 1, salt: encoded(salt), iv: encoded(iv), data: encoded(new Uint8Array(data)) });
}
export async function decrypt(file: string, password: string): Promise<Snapshot> {
  if (file.length > 1_000_000) throw new Error('快照文件过大。');
  const value = JSON.parse(file);
  if (value.schema !== 1 || typeof value.salt !== 'string' || typeof value.iv !== 'string'
      || typeof value.data !== 'string') throw new Error('快照文件格式无效。');
  const salt = bytes(value.salt);
  const iv = bytes(value.iv);
  if (salt.length !== 16 || iv.length !== 12) throw new Error('快照文件格式无效。');
  const data = await crypto.subtle.decrypt({ name: 'AES-GCM', iv }, await encryptionKey(password, salt), bytes(value.data));
  const snapshot = JSON.parse(new TextDecoder().decode(data)) as Snapshot;
  both(snapshot);
  return snapshot;
}
export async function inventory(snapshot: Snapshot) {
  return { source: snapshot.source, course: snapshot.course, origin: snapshot.origin, tab: snapshot.tab,
    digest: hex(await crypto.subtle.digest('SHA-256', encoder.encode(JSON.stringify(snapshot)))),
    available: snapshot.entries.map(entry => label[entry.kind]), missing: snapshot.missing };
}
async function verify(snapshot: Snapshot, operation: string) {
  const session = await readSession();
  if (session.guest || !uuid.test(operation)) throw new Error('请以绑定目标账号登录。');
  const { course, source, digest, tab } = await inventory(snapshot);
  const response = await fetch('/api/history-recovery/verify', {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
    body: JSON.stringify({ course, source, digest, tab, operation }),
  });
  if (!response.ok || (await response.json()).owner !== session.owner)
    throw new Error('此快照未获当前账号的绑定授权。');
  return { owner: session.owner, digest };
}

async function validateAgainstCourse(snapshot: Snapshot, entries: Entry[]) {
  const needsCourse = entries.some(entry => ['reading', 'bookmark'].includes(entry.kind));
  const course = needsCourse ? await readCourse(snapshot.course) : undefined;
  const om = entries.some(entry => !['reading', 'bookmark'].includes(entry.kind))
    ? await readClassroomProgress(snapshot.course) : undefined;
  if (om && om.job.job_id !== snapshot.job) throw new Error('课堂任务已变化，请跳过这些位置。');
  const scenes = om?.classroom?.scenes ?? (om?.classroom?.scene ? [om.classroom.scene] : []);
  const handout = entries.some(entry => entry.kind === 'handout')
    ? await requestHandout(snapshot.course, AbortSignal.timeout(15000)) : undefined;
  const anchors = new Set(['title', 'core', 'cases', 'summary']);
  if (handout?.draft?.reading.length) anchors.add('reading');
  handout?.draft?.core.forEach((_, i) => anchors.add('topic-' + i));
  handout?.draft?.cases.forEach(entry => anchors.add('case-' + entry.outlineId));
  for (const entry of entries) {
    const v = entry.value;
    const current = course?.head;
    const versioned = current?.scenes.find(scene => scene.scene_id === v.scene && scene.scene_version_id);
    const accepted = {
      bookmark: () => Object.keys(v).length === 1 || (!!versioned && v.version === current?.version
        && v.sceneVersion === versioned.scene_version_id
        && bookmarkIndex(v as unknown as Parameters<typeof bookmarkIndex>[0], snapshot.course) >= 0),
      reading: () => !!versioned && v.version === current?.version
        && (v.visited as string[]).every(id => current?.scenes.some(scene => scene.scene_id === id)),
      scene: () => scenes.some(scene => scene.id === v.scene),
      speech: () => scenes.some(scene => scene.id === entry.scene && scene.actions.some(action =>
        !!action && typeof action === 'object' && 'type' in action && action.type === 'speech'
        && 'id' in action && action.id === v.id)),
      handout: () => handout?.status === 'ready' && anchors.has(v.anchor as string),
    }[entry.kind]();
    if (!accepted) throw new Error(label[entry.kind] + '与当前版本不符，请跳过或重新核对。');
  }
}

function equivalent(raw: string, expected: RecordValue) {
  try {
    const value = JSON.parse(raw) as RecordValue;
    return Object.keys(value).length === Object.keys(expected).length &&
      Object.keys(expected).every(field => JSON.stringify(value[field]) === JSON.stringify(expected[field]));
  } catch { return false; }
}

type Write = { area: Area; name: string; before: string | null; after: string };
function rollback(writes: Write[]) {
  let remaining = 0;
  for (const entry of [...writes].reverse()) {
    try {
      const storage = store(entry.area);
      if (storage.getItem(entry.name) !== entry.after) continue;
      if (entry.before === null) storage.removeItem(entry.name);
      else storage.setItem(entry.name, entry.before);
    } catch { remaining++; }
  }
  if (remaining) throw new Error('部分位置无法自动还原。请保留快照并重试撤销。');
}
export async function restore(snapshot: Snapshot, operation: string, selected: number[]) {
  both(snapshot);
  const entries = selected.map(i => snapshot.entries[i]);
  if (!entries.length || entries.some(entry => !entry)) throw new Error('请选择要恢复的位置。');
  const { owner, digest } = await verify(snapshot, operation);
  await validateAgainstCourse(snapshot, entries);
  if ((await verify(snapshot, operation)).owner !== owner) throw new Error('账号已变化，恢复已停止。');
  const writes: Write[] = [];
  for (const entry of entries) {
    const [area, name] = key(snapshot, entry, owner);
    const before = store(area).getItem(name);
    const after = JSON.stringify(entry.value);
    if (before === after || (before !== null && equivalent(before, entry.value))) continue;
    if (before !== null) throw new Error(label[entry.kind] + '已有不同位置。请保留现有位置或跳过此项。');
    writes.push({ area, name, before, after });
  }
  const journal = `edumind:history-recovery:${operation}:${owner}:${digest}`;
  const priorValue = sessionStorage.getItem(journal);
  const prior = JSON.parse(priorValue ?? '[]') as number[];
  const written = entries.flatMap(entry => {
    const [area, name] = key(snapshot, entry, owner);
    return writes.some(write => write.area === area && write.name === name)
      ? [snapshot.entries.indexOf(entry)] : [];
  });
  const applied: Write[] = [];
  try {
    if (writes.length) sessionStorage.setItem(journal, JSON.stringify([...new Set([...prior, ...written])]));
    for (const entry of writes) {
      const storage = store(entry.area);
      if (storage.getItem(entry.name) !== entry.before) throw new Error('另一个标签页修改了位置。');
      applied.push(entry);
      storage.setItem(entry.name, entry.after);
      if (storage.getItem(entry.name) !== entry.after) throw new Error('位置回读校验失败。');
    }
    if ((await verify(snapshot, operation)).owner !== owner) throw new Error('账号已变化，恢复已停止。');
  } catch (failure) {
    rollback(applied);
    if (priorValue === null) sessionStorage.removeItem(journal);
    else sessionStorage.setItem(journal, priorValue);
    throw failure;
  }
  return writes.length;
}

export async function undoRestore(snapshot: Snapshot, operation: string) {
  both(snapshot);
  const { owner, digest } = await verify(snapshot, operation);
  const journal = `edumind:history-recovery:${operation}:${owner}:${digest}`;
  const indices = JSON.parse(sessionStorage.getItem(journal) ?? '[]') as number[];
  rollback(indices.map(index => {
    const entry = snapshot.entries[index];
    const [area, name] = key(snapshot, entry, owner);
    return { area, name, before: null, after: JSON.stringify(entry.value) };
  }));
  sessionStorage.removeItem(journal);
}
