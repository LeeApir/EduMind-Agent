import { expect, it, vi } from 'vitest';
import { atCue, bookmarkIndex, readBookmark, saveBookmark } from '../src/lessons/bookmark';
it('resolves a cue only in its original owner, edition, round and scene version',()=>{
  const saved=atCue(2);
  saveBookmark('original',saved);
  expect(bookmarkIndex(readBookmark('original'))).toBe(2);
  expect(readBookmark('other')).toBeNull();
  for(const record of [{course:saved.course},{...saved,sceneVersion:'old'},{...saved,edition:'old'},{...saved,round:'found'}]) {
    expect(bookmarkIndex(record)).toBe(-1);
  }
});
it('retains new positions in memory when storage writes fail',()=>{
  const spy=vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw Error('quota');});
  try {
    saveBookmark('limited',atCue(4));
    expect(bookmarkIndex(readBookmark('limited'))).toBe(4);
  } finally {spy.mockRestore();}
});
