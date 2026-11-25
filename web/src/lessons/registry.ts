import type { SceneProjection } from '../api/freeCourses';
import { bindStack, stackPlan, type StackLesson } from './t127';
import { binaryPlan, bindLesson, type BinaryLesson } from './t131';

export type ClassroomLesson = BinaryLesson | StackLesson;

export function planFor(course: string) {
  return [binaryPlan, stackPlan].find(plan => plan.course === course);
}

export function bindClassroom(scene: SceneProjection): ClassroomLesson | undefined {
  return scene.course_id === stackPlan.course ? bindStack(scene) : bindLesson(scene);
}
