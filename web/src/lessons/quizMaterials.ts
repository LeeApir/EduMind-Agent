import type { InjectionKey } from 'vue';
import type { GeneratedClassroom } from '../api/freeCourses';
import type { QuizFeedback, SubmittedQuiz } from '../api/basicQuiz';
import type { Handout } from '../api/courseGenerationJobs';

export type MaterialTarget = { scene: string; chapter?: number };
export type MaterialContext = {
  course: string;
  classroom?: GeneratedClassroom | null;
  handout?: () => Promise<Handout>;
  forbidden: () => void;
  open: (target: MaterialTarget, submission: string, question: string) => void;
};

export function findScene(classroom: GeneratedClassroom | null | undefined, id: string): { id: string; outlineId?: string } | undefined {
  const scenes = classroom?.scenes ?? (classroom?.scene ? [classroom.scene] : []);
  const matches = scenes.filter(scene => scene.id === id);
  return matches.length === 1 ? matches[0] : undefined;
}

export async function resolveChapter(context: MaterialContext, topic: QuizFeedback['topics'][number]) {
  const scene = findScene(context.classroom, topic.scene);
  const chapter = /^ch([1-9]\d*)$/.exec(topic.chapter ?? '');
  if (!context.handout || !scene || !scene.outlineId || !chapter) return;
  const number = Number(chapter[1]);
  const handout = await context.handout();
  if (handout.status === 'ready' && handout.draft?.core[number - 1]?.outlineIds.includes(scene.outlineId)) return number;
}

export function sameReview(a: SubmittedQuiz, b: SubmittedQuiz) {
  return a.version === b.version && a.paper === b.paper && a.generation === b.generation
    && a.submission === b.submission;
}

export const materialContext: InjectionKey<MaterialContext> = Symbol('quizMaterials');
