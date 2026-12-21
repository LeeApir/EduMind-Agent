import type { LessonPlan } from './lesson';
import { planFor } from './registry';

export interface Bookmark {
  course: string;
  demo?: string;
  schema?: number;
  version?: number;
  scene?: string;
  sceneVersion?: string;
  edition?: string;
  round?: string;
  cue?: string;
}
const unwritten = new Set<string>();
const cache = new Map<string, Bookmark | null>();
const key = (owner:string) => 'edumind:free:classroom-bookmark:'+owner;
export function readBookmark(owner:string): Bookmark | null {
  if (!owner) return null;
  if (unwritten.has(owner)) return cache.get(owner) ?? null;
  try {
    const raw = localStorage.getItem(key(owner));
    const data = raw && JSON.parse(raw);
    return data && typeof data.course === 'string' ? data : null;
  } catch { return cache.get(owner) ?? null; }
}
export function saveBookmark(owner:string, value:Bookmark | null) {
  if (!owner) return;
  cache.set(owner,value);
  try {
    if (value) localStorage.setItem(key(owner), JSON.stringify(value));
    else localStorage.removeItem(key(owner));
    unwritten.delete(owner);
  } catch { unwritten.add(owner); }
}
export function atCue(plan: LessonPlan, index: number): Bookmark {
  const cue = plan.cues[index]!;
  return {
    course: plan.course, schema: 1, version: plan.version, scene: plan.scene,
    sceneVersion: plan.sceneVersion, edition: plan.edition,
    round: plan.rounds[cue.round]!.id, cue: cue.id,
  };
}
export function bookmarkIndex(saved: Bookmark | null, course: string): number {
  const plan = planFor(course);
  if (!plan || !saved || saved.course !== course || saved.schema !== 1 || saved.version !== plan.version ||
      saved.scene !== plan.scene || saved.sceneVersion !== plan.sceneVersion || saved.edition !== plan.edition) return -1;
  return plan.cues.findIndex(cue => cue.id === saved.cue && plan.rounds[cue.round]!.id === saved.round);
}

function generatedKey(owner: string, course: string) {
  return `edumind:classroom:position:${owner}:${course}`;
}

export function readGeneratedPosition(owner: string, course: string, job: string): string | undefined {
  try {
    const stored = JSON.parse(localStorage.getItem(generatedKey(owner, course)) ?? 'null');
    if (stored?.job === job && typeof stored.scene === 'string') return stored.scene;
  } catch { /* Optional browser storage. */ }
}

export function saveGeneratedPosition(owner: string, course: string, job: string, scene: string) {
  if (!owner) return;
  try {
    localStorage.setItem(generatedKey(owner, course), JSON.stringify({ job, scene }));
  } catch { /* Optional browser storage. */ }
}

export interface SpeechPosition { id: string; elapsed: number }
export function coursePositions(owner: string, course: string, job: string) {
  const prefix = generatedKey(owner, course) + ':' + job;
  function read(key: string) {
    try { return JSON.parse(localStorage.getItem(prefix + key) ?? 'null'); }
    catch { return null; }
  }
  function write(key: string, value: unknown) {
    if (!owner) return;
    try { localStorage.setItem(prefix + key, JSON.stringify(value)); }
    catch { /* Optional storage. */ }
  }
  return {
    speech(scene: string): SpeechPosition | undefined {
      const item = read(':speech:' + scene);
      if (typeof item?.id === 'string' && Number.isFinite(item.elapsed) && item.elapsed >= 0) return item;
    },
    saveSpeech(scene: string, position: SpeechPosition | null) { write(':speech:' + scene, position); },
    reading(): { anchor: string; offset: number } | undefined {
      const item = read(':reading');
      if (typeof item?.anchor === 'string' && Number.isFinite(item.offset)) return item;
    },
    saveReading(anchor: string, offset: number) { write(':reading', { anchor, offset }); },
  };
}
