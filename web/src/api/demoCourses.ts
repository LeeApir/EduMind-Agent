import { FreeCourseError, type SceneProjection } from './freeCourses';

export interface DemoCourse {
  topic: string;
  course_id: string;
  title: string;
  original_goal: string;
  version: number;
}

export interface DemoLesson {
  item: DemoCourse;
  scene: SceneProjection;
  questions: { question: string }[];
}

export async function listDemoCourses(signal?: AbortSignal): Promise<DemoCourse[]> {
  const response = await fetch('/api/demo-courses', { signal, cache: 'no-store' });
  if (response.status === 404) return [];
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_LIST_UNAVAILABLE');
  const data = await response.json();
  if (!Array.isArray(data?.items)) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return data.items;
}

export async function readDemoCourse(topic: string, signal?: AbortSignal): Promise<DemoLesson> {
  const response = await fetch('/api/demo-courses/' + encodeURIComponent(topic), { signal, cache: 'no-store' });
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_UNAVAILABLE');
  const data: DemoLesson = await response.json();
  if (data.item?.topic !== topic || data.scene?.course_id !== data.item.course_id ||
      data.scene.course_version !== data.item.version || !Array.isArray(data.scene.blocks) ||
      !Array.isArray(data.scene.actions) || !Array.isArray(data.questions)) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return data;
}
