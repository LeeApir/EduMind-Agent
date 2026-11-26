export interface TeachingCue {
  id: string;
  round: number;
  ms: number;
  say: string;
  frame?: string;
  plates?: 1 | 2;
  motion?: 'place' | 'lift';
  tag?: string;
  showOutput?: boolean;
}

export interface ReadingCase {
  id: string;
  question: string;
  frame: number;
  lines: readonly [number, number];
  highlights: readonly number[];
  paragraph?: number;
  call?: string;
}

export interface LessonPlan {
  course: string;
  version: number;
  scene: string;
  sceneVersion: string;
  edition: string;
  title: string;
  goal: string;
  cues: readonly TeachingCue[];
  rounds: readonly { id: string; title: string; start: number; end: number }[];
  cases: readonly ReadingCase[];
  review: Readonly<Record<string, string>>;
}
