import { FreeCourseError, readCourse, type SceneProjection } from './freeCourses';

export interface DemoCourse {
  topic: string;
  course_id: string;
  title: string;
  version: number;
}

export interface DemoScene {
  title: string;
  scene: SceneProjection;
  questions: { question: string }[];
}

export interface DemoLesson {
  item: DemoCourse;
  scenes: DemoScene[];
}

export async function listDemoCourses(signal?: AbortSignal): Promise<DemoCourse[] | null> {
  const response = await fetch('/api/demo-courses', { signal, cache: 'no-store' });
  if (response.status === 404) return null;
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_LIST_UNAVAILABLE');
  const data = await response.json();
  if (!Array.isArray(data?.items)) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return data.items;
}

export async function readDemoCourse(topic: string, signal?: AbortSignal): Promise<DemoLesson> {
  const response = await fetch('/api/demo-courses/' + encodeURIComponent(topic), { signal, cache: 'no-store' });
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_UNAVAILABLE');
  const data: DemoLesson = await response.json();
  if (!data.item || (data.item.topic !== topic && data.item.course_id !== topic) ||
      !Array.isArray(data.scenes) || !data.scenes.length ||
      !data.scenes.every(({scene, questions}) => scene?.course_id === data.item.course_id &&
        scene.course_version === data.item.version && Array.isArray(scene.blocks) &&
        Array.isArray(scene.actions) && Array.isArray(questions))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return data;
}

export async function readAccessibleCourse(id: string, signal?: AbortSignal) {
  try {
    return { course: await readCourse(id, signal) };
  } catch (failure) {
    if (!(failure instanceof FreeCourseError) || ![403, 404].includes(failure.status)) throw failure;
    return { demo: await readDemoCourse(id, signal) };
  }
}
