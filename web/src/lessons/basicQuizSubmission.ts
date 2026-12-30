import { computed, onBeforeUnmount, shallowRef } from 'vue';
import { readSession, SessionError } from '../api/auth';
import { isReviewFor, readBasicQuiz, submitBasicQuiz, type ReadyQuiz, type SubmittedQuiz } from '../api/basicQuiz';
import { FreeCourseError } from '../api/freeCourses';
import type { DraftAccessFailure } from './basicQuizDraft';

export function useBasicQuizSubmission(
  course: string, owner: string, quiz: ReadyQuiz,
  save: () => Promise<boolean>, revision: () => number,
  onAccessFailure: (reason: DraftAccessFailure) => void,
) {
  const review = shallowRef<SubmittedQuiz>();
  const busy = shallowRef(false);
  const feedback = shallowRef('');
  const command = shallowRef<{ key: string; revision: number; blanks: boolean }>();
  const controller = new AbortController();
  const frozen = computed(() => busy.value || Boolean(command.value) || Boolean(review.value));
  let verifyFirst = false;

  function signal() {
    return AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  }

  function authFailed(error: unknown) {
    if ((error instanceof FreeCourseError || error instanceof SessionError) && [401, 403, 404].includes(error.status)) {
      onAccessFailure('forbidden');
      return true;
    }
    return false;
  }

  async function reconcile(expectedRevision: number) {
    const current = await readBasicQuiz(course, signal());
    if (controller.signal.aborted) return false;
    const identity = await readSession(signal());
    if (controller.signal.aborted) return false;
    if (identity.owner !== owner) {
      onAccessFailure('forbidden');
      return false;
    }
    if (isReviewFor(current, quiz)) {
      command.value = undefined;
      review.value = current;
      feedback.value = '';
      return false;
    }
    if (current.state !== 'ready' || current.version !== quiz.version || current.paper !== quiz.paper
      || current.generation !== quiz.generation || current.draft.revision !== expectedRevision) {
      onAccessFailure('changed');
      return false;
    }
    return true;
  }

  async function submit(blanks: boolean) {
    if (busy.value || review.value || controller.signal.aborted) return;
    busy.value = true;
    feedback.value = '';
    try {
      if (!command.value && !await save()) return;
      if (controller.signal.aborted) return;
      const identity = await readSession(signal());
      if (controller.signal.aborted) return;
      if (identity.owner !== owner) {
        onAccessFailure('forbidden');
        return;
      }
      command.value ??= { key: crypto.randomUUID(), revision: revision(), blanks };
      const attempt = command.value;
      if (verifyFirst && !await reconcile(attempt.revision)) return;
      if (controller.signal.aborted) return;
      const result = await submitBasicQuiz(course, quiz, attempt.revision, attempt.blanks, identity.csrf, attempt.key, signal());
      if (!controller.signal.aborted) {
        review.value = result;
        command.value = undefined;
      }
    } catch (error) {
      if (controller.signal.aborted || authFailed(error)) return;
      if (error instanceof FreeCourseError && error.code === 'CONFIRM_BLANKS') {
        command.value = undefined;
        verifyFirst = false;
        feedback.value = '服务端发现还有未答题，请重新核对并确认。';
        return 'confirm' as const;
      }
      if (error instanceof FreeCourseError && ['STALE_VERSION', 'DRAFT_CONFLICT'].includes(error.code)) {
        onAccessFailure('changed');
        return;
      }
      if (!command.value || (error instanceof FreeCourseError && error.status < 500 && error.code !== 'ALREADY_SUBMITTED')) {
        command.value = undefined;
        feedback.value = '暂时无法提交，请重新检查后再试。';
        return;
      }
      verifyFirst = true;
      feedback.value = '提交结果尚未确认。请重新核对提交状态。';
      try {
        if (await reconcile(command.value.revision)) feedback.value = '仍未确认提交成功。可以重试本次提交。';
      } catch (inspection) {
        if (!controller.signal.aborted) authFailed(inspection);
      }
    } finally {
      busy.value = false;
    }
  }

  onBeforeUnmount(() => controller.abort());
  return { review, busy, feedback, frozen, command, submit };
}
