import { stackPlan } from './t127';
import { binaryPlan } from './t131';

const illustratedCourses = [
  { plan: stackPlan, kind: 'stack', title: '栈与后进先出', keywords: ['栈', '盘子', '后进先出', '先进后出', 'stack', 'push', 'pop', 'lifo'] },
  { plan: binaryPlan, kind: 'binary', title: '二分查找', keywords: ['查找', '二分', '折半', '搜索', '有序数组', '升序数组', 'binary search'] },
] as const;

export const normalizeCourseSearch = (value: string) => value.trim().normalize('NFKC').toLowerCase();
export function illustrationFor(courseId: string, version: number | null) {
  return illustratedCourses.find(item => item.plan.course === courseId && (version ?? 0) >= item.plan.version);
}
export const illustrationOrder = (item: ReturnType<typeof illustrationFor>) =>
  item ? illustratedCourses.indexOf(item) : illustratedCourses.length;
