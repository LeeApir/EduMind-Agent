import evidence from '../../../docs/acceptance/phase-1.5-binary-search-program-frames-t130/browser-verification.json';
import type { SceneProjection } from '../../src/api/freeCourses';
import { cues, t131 } from '../../src/lessons/t131';

export function projection(): SceneProjection {
  return {
    course_id:t131.course, course_version:2, scene_id:t131.scene, scene_version_id:t131.sceneVersion,
    generation_source:{origin:'binary_search_model_generation',candidate_digest:t131.digest,prompt_version:'binary-search-program-frames-v1'},
    actions:cues.map((_,i)=>({type:'show_step',anchor_id:'binary-search-state',step_index:i})),
    blocks:[
      {kind:'code',anchor_id:'binary-search-code',source:Array(16).fill('  /* line */').join('\n')},
      ...['text-0','text-1','text-2','text-3','text-4','summary'].map(id=>({kind:'text',anchor_id:'binary-search-'+id,markdown:id})),
      {kind:'visualization',anchor_id:'binary-search-state',visualization_type:'binary-search',steps:evidence.frames.map(frame=>({
        binary_search_frame:{...frame,code_anchor:'binary-search-code',note:'program'},
        highlight_ids:frame.mid === null ? [] : ['index-'+frame.mid],
        elements:[2,5,8,12,16].map((value,i)=>({id:'index-'+i,label:String(value)}))
      }))}
    ]
  } as unknown as SceneProjection;
}
