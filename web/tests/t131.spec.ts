import { describe, expect, it } from 'vitest';
import evidence from '../../docs/acceptance/phase-1.5-binary-search-program-frames-t130/browser-verification.json';
import { bindLesson } from '../src/lessons/t131';
import { projection } from './fixtures/t131';
describe('T131 teaching cues',()=>{
  it('binds all six program steps to the approved presentation',()=>{
    expect(bindLesson(projection())?.frames.map(f=>[f.frame_id,f.line])).toEqual(evidence.frames.map(f=>[f.frame_id,f.line]));
  });
  it('falls back on mismatched version, incomplete trace or invalid code line',()=>{
    const scene=projection();
    expect(bindLesson({...scene,course_version:1})).toBeUndefined();
    expect(bindLesson({...scene,actions:[]})).toBeUndefined();
    const visual=scene.blocks.find(b=>b.kind==='visualization')!;
    visual.steps[2].binary_search_frame!.line=50;
    expect(bindLesson(scene)).toBeUndefined();
    visual.steps.pop();
    expect(bindLesson(scene)).toBeUndefined();
  });
});
