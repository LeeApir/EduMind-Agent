import { cues, rounds, t131 } from './t131';

export interface Bookmark {
  course: string;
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
export function atCue(index:number): Bookmark {
  const cue = cues[index]!;
  return {course:t131.course,schema:1,version:t131.version,scene:t131.scene,sceneVersion:t131.sceneVersion,
    edition:t131.edition,round:rounds[cue.round].id,cue:cue.id};
}
export function bookmarkIndex(saved:Bookmark | null):number {
  if (!saved || saved.course !== t131.course || saved.schema !== 1 || saved.version !== t131.version ||
      saved.scene !== t131.scene || saved.sceneVersion !== t131.sceneVersion || saved.edition !== t131.edition) return -1;
  return cues.findIndex(cue=>cue.id===saved.cue && rounds[cue.round].id===saved.round);
}
