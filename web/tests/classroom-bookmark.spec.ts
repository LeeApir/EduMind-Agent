import { stackPlan } from '../src/lessons/t127';
import { binaryPlan } from '../src/lessons/t131';
import { expect, it, vi } from 'vitest';
import { atCue, bookmarkIndex, readBookmark, saveBookmark } from '../src/lessons/bookmark';
it('resolves a cue only in its original owner, edition, round and scene version',()=>{
  const saved=atCue(binaryPlan, 2);
  saveBookmark('original',saved);
  expect(bookmarkIndex(readBookmark('original'), binaryPlan.course)).toBe(2);
  expect(readBookmark('other')).toBeNull();
  for(const record of [{course:saved.course},{...saved,sceneVersion:'old'},{...saved,edition:'old'},{...saved,round:'found'}]) {
    expect(bookmarkIndex(record, binaryPlan.course)).toBe(-1);
  }
});
it('retains new positions in memory when storage writes fail',()=>{
  const spy=vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw Error('quota');});
  try {
    saveBookmark('limited',atCue(binaryPlan, 4));
    expect(bookmarkIndex(readBookmark('limited'), binaryPlan.course)).toBe(4);
  } finally {spy.mockRestore();}
});

it('distinguishes stack sentences sharing a frame and rejects a bookmark for the other course', () => {
  for (const index of [7, 8, 9, 10, 11]) {
    const bookmark = atCue(stackPlan, index);
    expect(bookmarkIndex(bookmark, stackPlan.course)).toBe(index);
    expect(bookmarkIndex(bookmark, binaryPlan.course)).toBe(-1);
    expect(bookmarkIndex({ ...bookmark, cue: stackPlan.cues[index]!.frame }, stackPlan.course)).toBe(-1);
  }
});
