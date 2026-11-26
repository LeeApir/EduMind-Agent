import type { BinarySearchFrame, SceneProjection } from '../api/freeCourses';
import type { LessonPlan } from './lesson';
import { validSearchFrame } from './binaryFrame';

export const t131 = {
  course: 'c35f95b9-255b-497c-bf0c-679088d956de',
  version: 2,
  scene: '1f112bc1-87d5-4ebb-8647-0901beba4287',
  sceneVersion: 'd9a07d5b-4dc0-4648-abcb-975613e81d43',
  digest: '8a50ff336b5d3f6695b2e3c1b75ab7408f7bc8d244369cd0e13d5534ad4aad64',
  edition: 't131-lesson-v1',
};

export const rounds = [
  { id: 'shrink-right', title: '第 1 轮 · 排除右段', question: '2.1 为什么可以排除下标 2–4？', start: 0, end: 2, lines: [4,14] },
  { id: 'shrink-left', title: '第 2 轮 · 排除左端', question: '2.2 为什么可以排除下标 0？', start: 3, end: 4, lines: [5,14] },
  { id: 'found', title: '第 3 轮 · 找到目标', question: '2.3 为什么返回 1？', start: 5, end: 5, lines: [5,8] },
] as const;

export const cues = [
  { id: 'bounds', round: 0, frame: 'f0', ms: 4200, say: '我们在升序数组里找 5。从下标 0 到 4 都有可能，先把两端都留在候选区间里。' },
  { id: 'compare-eight', round: 0, frame: 'f1', ms: 5200, say: '第 1 轮先比中间的 8。数组是升序的，8 已经比 5 大，后面的 12 和 16 只会更大。' },
  { id: 'move-right', round: 0, frame: 'f2', ms: 5700, say: '下标 2–4 都可以排除。right 移到 mid 的前一格，也就是 1。本轮用于比较的 mid 仍是 2。' },
  { id: 'compare-two', round: 1, frame: 'f3', ms: 4900, say: '进入下一轮，在 [0,1] 里重算中点。整数除法向下取整，所以 mid 是 0。这次比到的是 2，比目标 5 小。' },
  { id: 'move-left', round: 1, frame: 'f4', ms: 5700, say: '升序数组里，中点及其左边的值都不会比中点大。这一轮左边已经到头，只需排除下标 0。left 移到 1，mid 仍是 0。' },
  { id: 'return-index', round: 2, frame: 'f5', ms: 0, say: '区间 [1,1] 只剩下标 1。第 3 轮算出 mid = 1，那里正好是 5，于是程序返回它的下标 1。' },
] as const;

export const binaryPlan: LessonPlan = {
  ...t131, title: '二分查找', goal: '看懂每一轮为什么能排除一段区间。',
  rounds, cues,
  cases: rounds.map((round, i) => ({
    ...round, frame: round.end, highlights: [[13], [11], [8]][i]!,
    paragraph: i < 2 ? i + 2 : undefined,
  })),
  review: { increase_left: 'shrink-left', decrease_right: 'shrink-right', found_index: 'found', missing_result: 'binary-missing' },
};

export interface BinaryLesson {
  kind: 'binary';
  plan: LessonPlan;
  values: string[];
  frames: BinarySearchFrame[];
  lines: string[];
  paragraphs: string[];
  summary: string;
}

export const binaryValues = ['2','5','8','12','16'];

export function bindLesson(scene: SceneProjection): BinaryLesson | undefined {
  const source = scene.generation_source;
  if (scene.course_id !== t131.course || scene.course_version !== t131.version ||
      scene.scene_id !== t131.scene || scene.scene_version_id !== t131.sceneVersion ||
      source?.origin !== 'binary_search_model_generation' || source.candidate_digest !== t131.digest ||
      source.prompt_version !== 'binary-search-program-frames-v1') return;

  const block = (name: string) => scene.blocks.find(item => item.anchor_id === 'binary-search-' + name);
  const code = block('code');
  const visual = block('state');
  if (code?.kind !== 'code' || typeof code.source !== 'string' || visual?.kind !== 'visualization' ||
      visual.visualization_type !== 'binary-search' || !Array.isArray(visual.steps) ||
      visual.steps.length !== cues.length || scene.actions.length !== cues.length) return;
  const lines = code.source.trimEnd().split('\n');
  const values = binaryValues;
  const frames: BinarySearchFrame[] = [];
  for (const [i, step] of visual.steps.entries()) {
    const frame = step?.binary_search_frame;
    const action = scene.actions[i] as Record<string,unknown> | null;
    if (!action || Object.keys(action).length !== 3 || action.type !== 'show_step' ||
        action.anchor_id !== visual.anchor_id || action.step_index !== i ||
        !step || !Array.isArray(step.elements) || step.elements.length !== values.length ||
        !step.elements.every((el, n) => typeof el === 'object' && el !== null && 'id' in el && 'label' in el && el.id === 'index-' + n && el.label === values[n]) ||
        !frame || frame.code_anchor !== code.anchor_id || frame.target !== 5 ||
        !validSearchFrame(scene, frame, i, step.elements as {label:string}[]) ||
        frame.frame_id !== cues[i]!.frame ||
        frame.phase !== ['initial','compare','narrowed','compare','narrowed','found'][i] ||
        frame.line !== [4,10,13,10,11,8][i] || !Array.isArray(step.highlight_ids) ||
        step.highlight_ids.join() !== (frame.mid === null ? '' : 'index-' + frame.mid)) return;
    const previous = frames[i - 1];
    if (frame.phase === 'narrowed' && (previous?.phase !== 'compare' || previous.mid !== frame.mid ||
        frame.comparison_frame_id !== previous.frame_id || frame.recomputed_mid !== false)) return;
    if (frame.phase === 'initial' && (frame.left !== 0 || frame.right !== values.length-1)) return;
    if (previous && frame.phase !== 'narrowed' && (frame.left !== previous.left || frame.right !== previous.right)) return;
    if (previous && frame.phase === 'narrowed' && (frame.updated_endpoint === 'right'
      ? frame.left !== previous.left || frame.comparison !== 'greater'
      : frame.updated_endpoint !== 'left' || frame.right !== previous.right || frame.comparison !== 'less')) return;
    if (frame.phase === 'found' && frame.returned !== frame.mid) return;
    frames.push(frame);
  }
  const text = (key: string) => {
    const item = block(key);
    return item?.kind === 'text' && typeof item.markdown === 'string' ? item.markdown : '';
  };
  const paragraphs = Array.from({length:5}, (_, i) => text('text-' + i));
  const summary = text('summary');
  if (paragraphs.some(body => !body) || !summary) return;
  return { kind: 'binary', plan: binaryPlan, values, frames, lines, paragraphs, summary };
}
