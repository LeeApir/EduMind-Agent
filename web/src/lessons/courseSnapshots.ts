import type { CourseGenerationJob, Handout } from '../api/courseGenerationJobs';
import { FreeCourseError } from '../api/freeCourses';

type Version = Pick<CourseGenerationJob, 'scheduler_version' | 'revision'>;

export function snapshotOrder(previous: Version, latest: Version) {
  if (previous.scheduler_version === 2) {
    return latest.scheduler_version === 2 ? latest.revision! - previous.revision! : -1;
  }
  return 1;
}

export async function followSnapshot<T>(
  current: T | undefined,
  read: () => Promise<T>,
  version: (value: T) => Version,
  fixed: (value: T) => unknown,
): Promise<T | undefined> {
  const latest = await read();
  if (!current) return latest;
  const order = snapshotOrder(version(current), version(latest));
  if (order < 0) return undefined;
  if (order > 0) return latest;
  if (JSON.stringify(latest) === JSON.stringify(current)) return current;

  // Clock and authorization projections may change without a committed revision.
  // Confirm those overlays with a fresh GET before replacing the displayed snapshot.
  const confirmed = await read();
  const after = snapshotOrder(version(current), version(confirmed));
  if (after > 0) return confirmed;
  if (after < 0) return undefined;
  if (JSON.stringify(fixed(current)) !== JSON.stringify(fixed(confirmed))
    || JSON.stringify(latest) !== JSON.stringify(confirmed)) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return confirmed;
}

export function fixedClassroomJob(job: CourseGenerationJob): unknown {
  return [job.job_id, job.course_id, job.goal, job.policy, job.stage, job.progress,
    job.status, job.error_code, job.diagnostic];
}

export function fixedHandout(handout: Handout): unknown {
  return [handout.course_id, handout.policy, handout.status, handout.error,
    handout.calls_used, handout.draft];
}

export function watchSnapshotReconnect(refresh: () => void) {
  const visible = () => { if (document.visibilityState === 'visible') refresh(); };
  const restored = (event: PageTransitionEvent) => { if (event.persisted) refresh(); };
  window.addEventListener('online', refresh);
  window.addEventListener('pageshow', restored);
  document.addEventListener('visibilitychange', visible);
  return () => {
    window.removeEventListener('online', refresh);
    window.removeEventListener('pageshow', restored);
    document.removeEventListener('visibilitychange', visible);
  };
}
