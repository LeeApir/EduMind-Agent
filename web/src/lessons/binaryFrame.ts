import type { BinarySearchFrame, SceneProjection } from '../api/freeCourses';

export function validSearchFrame(scene: SceneProjection, frame: BinarySearchFrame | undefined, index: number, elements: {label:string}[]): boolean {
  if (!frame || frame.frame_id !== `f${index}` || typeof frame.note !== 'string') return false;
  const code = scene.blocks.find(b => b.anchor_id === frame.code_anchor);
  const { left, right, mid, target, phase, comparison, line } = frame;
  if (code?.kind !== 'code' || !Number.isInteger(line) || line < 1 || line > code.source.trimEnd().split('\n').length ||
      !Number.isInteger(left) || !Number.isInteger(right) || left < 0 || left > right || right >= elements.length ||
      !Number.isInteger(target)) return false;
  if (phase === 'initial') return index === 0 && mid === null && comparison === null;
  if (mid === null || !Number.isInteger(mid) || mid < 0 || mid >= elements.length) return false;
  const value = Number(elements[mid]!.label);
  if (!Number.isInteger(value)) return false;
  if (phase === 'found') return index === 5 && mid >= left && mid <= right && comparison === 'equal' && value === target;
  if (comparison !== (value < target ? 'less' : value > target ? 'greater' : 'equal') || comparison === 'equal') return false;
  return phase === 'compare' ? mid === left + Math.floor((right - left) / 2) :
    phase === 'narrowed' && (comparison === 'less' ? left === mid + 1 : right === mid - 1);
}
