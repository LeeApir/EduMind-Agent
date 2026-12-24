import { FreeCourseError, readCourse, validGeneratedClassroom, type GeneratedClassroom, type SceneProjection } from './freeCourses';

const reviewLabels = {
  pending: '待教学验收',
  passed: '教学验收通过',
  teaching_failed: '教学验收未通过',
};

export function testCourseReview(review?: keyof typeof reviewLabels) {
  return review && reviewLabels[review];
}

export interface DemoCourse {
  topic: string;
  course_id: string;
  title: string;
  version: number;
  review?: keyof typeof reviewLabels;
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

export interface GeneratedDemoLesson {
  item: DemoCourse;
  om_classroom: GeneratedClassroom;
}

export async function listDemoCourses(signal?: AbortSignal): Promise<DemoCourse[] | null> {
  const response = await fetch('/api/demo-courses', { signal, cache: 'no-store' });
  if (response.status === 404) return null;
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_LIST_UNAVAILABLE');
  const data = await response.json();
  if (!Array.isArray(data?.items)) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return data.items;
}

export async function readDemoCourse(topic: string, signal?: AbortSignal): Promise<DemoLesson | GeneratedDemoLesson> {
  const response = await fetch('/api/demo-courses/' + encodeURIComponent(topic), { signal, cache: 'no-store' });
  if (!response.ok) throw new FreeCourseError(response.status, 'DEMO_UNAVAILABLE');
  const data: DemoLesson | GeneratedDemoLesson = await response.json();
  if (!data?.item || (data.item.topic !== topic && data.item.course_id !== topic)) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  if ('om_classroom' in data) {
    if (!testCourseReview(data.item.review) || !validGeneratedClassroom(data.om_classroom, data.item.course_id)) {
      throw new FreeCourseError(502, 'INVALID_RESPONSE');
    }
    return data;
  }
  if (!Array.isArray(data.scenes) || !data.scenes.length ||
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
    const demo = await readDemoCourse(id, signal);
    return 'om_classroom' in demo ? { sharedClassroom: demo } : { demo };
  }
}
