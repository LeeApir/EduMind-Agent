import type { SceneProjection, StackCourseFrame } from '../api/freeCourses';
import type { LessonPlan } from './lesson';

export const stackPlan: LessonPlan = {
  course: 'c80981bb-0885-466a-839b-0ae30a59cdca',
  version: 2,
  scene: 'a5ddb534-acc6-479e-a4d5-997073060cfb',
  sceneVersion: '1a027849-09d9-4874-b0be-e73ffeac4224',
  edition: 't127-lesson-v1',
  title: '栈', goal: '看懂栈顶如何随入栈、出栈而变化。',
  rounds: [
    { id: 'plates', title: '从一摞盘子认识栈', start: 0, end: 2 },
    { id: 'operations', title: '认识栈顶、入栈、出栈', start: 3, end: 5 },
    { id: 'pop', title: '从栈顶取出 8', start: 6, end: 8 },
    { id: 'push', title: '把 5 放入栈顶', start: 9, end: 11 },
  ],
  cues: [
    { id: 'one-plate', round: 0, plates: 1, ms: 4200, say: '桌上已经有一只盘子。再放一只，只能叠在它上面。' },
    { id: 'cover-plate', round: 0, plates: 2, motion: 'place', ms: 4400, say: '第二只盖住第一只。拿盘子时，手最先碰到刚放上去的这只。' },
    { id: 'uncover-plate', round: 0, plates: 1, motion: 'lift', tag: '后进先出', ms: 5000, say: '上面的盘子拿走后，下面那只才露出来。这就是「后进先出」。' },
    { id: 'plate-top', round: 1, plates: 1, tag: '栈顶', ms: 4400, say: '现在露在最上面、可以直接拿到的那只盘子，就是栈顶。' },
    { id: 'plate-push', round: 1, plates: 2, motion: 'place', tag: 'push · 入栈', ms: 4600, say: '把新盘子放到栈顶叫入栈。新放上去的盘子成了栈顶。' },
    { id: 'plate-pop', round: 1, plates: 1, motion: 'lift', tag: 'pop · 出栈', ms: 4800, say: '从同一端取走最上面的盘子叫出栈。下面的盘子随即成为栈顶。' },
    { id: 'before-pop', round: 2, frame: 'f2', tag: 'pop() 前', ms: 4500, say: '换成数字来看。先放 3，再把 8 放在它上面，所以此刻栈顶是 8。' },
    { id: 'remove-eight', round: 2, frame: 'f3', motion: 'lift', ms: 4800, say: '执行 pop()，把最上面的 8 取走。下方的 3 留在原位，成为新栈顶。' },
    { id: 'explain-count', round: 2, frame: 'f3', ms: 6500, say: '取出的 8 已经交给 value。现在栈里只剩 3，count 从 2 变成了 1。' },
    { id: 'before-five', round: 3, frame: 'f3', showOutput: false, tag: 'push(5) 前', ms: 3900, say: '出栈后只剩 3。接下来把 5 放到 3 的上面。' },
    { id: 'place-five', round: 3, frame: 'f4', motion: 'place', ms: 4200, say: '执行 push(5)，5 成为新的栈顶，原来的 3 仍在栈底。' },
    { id: 'read-stack', round: 3, frame: 'f4', ms: 0, say: '从栈底向上读，结果是 [3, 5]。现在可以换一组数练一练。' },
  ],
  cases: [
    { id: 'setup', question: '2.1 从空栈放入 3 和 8', frame: 2, lines: [22,25], highlights: [24,25], paragraph: 3 },
    { id: 'pop', question: '2.2 出栈后，3 成为新栈顶', frame: 3, lines: [14,19], highlights: [16,17], paragraph: 4, call: 'pop()' },
    { id: 'push', question: '2.3 把 5 放入栈顶', frame: 4, lines: [7,12], highlights: [9,10], paragraph: 4, call: 'push(5)' },
  ],
  review: { first_pop: 'pop', after_push: 'push', pop_order: 'pop', final_top: 'pop' },
};

export interface StackFrame extends StackCourseFrame {
  values: string[];
  operation: string;
}
export interface StackLesson {
  kind: 'stack';
  plan: LessonPlan;
  frames: StackFrame[];
  lines: string[];
  paragraphs: string[];
  summary: string;
}

export function bindStack(scene: SceneProjection): StackLesson | undefined {
  const source = scene.generation_source;
  if (scene.course_id !== stackPlan.course || scene.course_version !== stackPlan.version ||
      scene.scene_id !== stackPlan.scene || scene.scene_version_id !== stackPlan.sceneVersion ||
      source?.origin !== 'stack_lifo_model_generation' ||
      source.candidate_digest !== '64e34811ab967f41009a01751feea658e2cc97d5c45b22c2daa79f46d9c99e58') return;

  const block = (name: string) => scene.blocks.find(item => item.anchor_id === 'stack-' + name);
  const code = block('code');
  const visual = block('state');
  const summary = block('summary');
  if (code?.kind !== 'code' || typeof code.source !== 'string' || summary?.kind !== 'text' || !summary.markdown ||
      visual?.kind !== 'visualization' || visual.visualization_type !== 'stack' ||
      !Array.isArray(visual.steps) || visual.steps.length !== 5 || scene.actions.length !== 5) return;
  const lines = code.source.trimEnd().split('\n');
  if (lines[15]?.trim() !== '--s->count;' || lines[16]?.trim() !== '*out = s->data[s->count];' ||
      lines[8]?.trim() !== 's->data[s->count] = value;' || lines[9]?.trim() !== '++s->count;') return;
  const states = [[], ['3'], ['3', '8'], ['3'], ['3', '5']];
  const calls = ['Stack s = {{0}, 0};', 'push(&s, 3)', 'push(&s, 8)', 'pop(&s, &value)', 'push(&s, 5)'];
  const frames: StackFrame[] = [];
  for (const [i, step] of visual.steps.entries()) {
    const frame = step?.stack_frame;
    const action = scene.actions[i] as Record<string, unknown> | null;
    const expected = states[i]!;
    if (!action || action.type !== 'show_step' || action.anchor_id !== visual.anchor_id || action.step_index !== i ||
        !frame || frame.frame_id !== 'f' + i || frame.code_anchor !== code.anchor_id || !frame.note ||
        frame.popped !== (i === 3 ? 8 : null) || !lines[frame.line - 1]?.includes(calls[i]!) ||
        !Array.isArray(step.elements) || step.elements.length !== expected.length ||
        !step.elements.every((el, n) => el && typeof el === 'object' && 'id' in el && el.id === 'slot-' + n &&
          'label' in el && el.label === expected[n]) ||
        step.highlight_ids?.join() !== (expected.length ? 'slot-' + (expected.length - 1) : '')) return;
    frames.push({ ...frame, operation: step.caption, values: step.elements.map(el => (el as { label: string }).label) });
  }
  const paragraphs: string[] = [];
  for (let i = 0; i < 6; i++) {
    const paragraph = block('text-' + i);
    if (paragraph?.kind !== 'text' || !paragraph.markdown) return;
    paragraphs.push(paragraph.markdown);
  }
  return { kind: 'stack', plan: stackPlan, frames, lines, paragraphs, summary: summary.markdown };
}
