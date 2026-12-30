import type { Router } from 'vue-router';
import type { ExistingExtension, ExtensionScope } from '../api/courseRecommendations';
import { FreeCourseError, readCourse } from '../api/freeCourses';
import { courseLocation } from '../router';
import { resumeQuery } from './analysisNavigation';

type ExtensionReturn = { scope: ExtensionScope; owner: string; scroll: number };
type ExtensionDraft = ExtensionReturn & { token: string; goal: string };
const drafts = new WeakMap<Router, ExtensionDraft>();
const returns = new WeakMap<Router, ExtensionReturn>();

export function extensionDraft(router: Router, token: unknown, owner: string) {
  const draft = drafts.get(router);
  return draft && draft.token === token && draft.owner === owner ? draft : undefined;
}

export async function stageExtension(router: Router, origin: ExtensionReturn, goal: string) {
  const token = crypto.randomUUID();
  const draft = { ...origin, token, goal };
  drafts.set(router, draft);
  returns.set(router, origin);
  const failure = await router.push({ name: 'learning', query: { extension: token } });
  if (failure && drafts.get(router) === draft) {
    drafts.delete(router);
    if (returns.get(router) === origin) returns.delete(router);
    throw new FreeCourseError(409, 'EXTENSION_NAVIGATION_FAILED');
  }
}

export function forgetExtension(router: Router, token: string) {
  if (drafts.get(router)?.token === token) drafts.delete(router);
}

export function returnFromExtension(router: Router, draft: ExtensionDraft) {
  forgetExtension(router, draft.token);
  const location = courseLocation(draft.scope.course, 'analysis');
  if (router.options.history.state.back === router.resolve(location).href) router.back();
  else void router.replace(location);
}

export function rememberExtensionReturn(router: Router, origin: ExtensionReturn) {
  returns.set(router, origin);
}

export function takeExtensionReturn(router: Router, owner: string, course: string, version: string) {
  const saved = returns.get(router);
  if (!saved || saved.owner !== owner || saved.scope.course !== course || saved.scope.version !== version) return;
  returns.delete(router);
  return saved;
}

export async function openExtensionCourse(router: Router, choice: ExistingExtension, signal: AbortSignal) {
  const target = choice.target;
  if (target.kind === 'shared') {
    signal.throwIfAborted();
    await router.push({ name: 'catalog', query: { release: target.course_id,
      course_version: target.course_version, anchor: target.node_id } });
    return;
  }
  let locator = choice.kind === 'resume_existing' ? choice.position : undefined;
  if (!locator) {
    const material = await readCourse(target.course_id, signal);
    const firstScene = material.om_classroom?.scenes?.[0]?.id;
    if (!firstScene) throw new FreeCourseError(404, 'EXTENSION_MATERIAL_UNAVAILABLE');
    locator = { kind: 'classroom', scene: firstScene };
  }
  signal.throwIfAborted();
  await router.push({ ...courseLocation(target.course_id, locator.kind === 'classroom' ? 'classroom' : 'reading'),
    query: resumeQuery(target.course_version, locator) });
}
