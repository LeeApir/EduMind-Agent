import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';
import { readSession, SessionError } from '../api/auth';
import { quizDraftContent, readBasicQuiz, saveBasicQuizDraft, type QuizDraft, type ReadyQuiz } from '../api/basicQuiz';
import { FreeCourseError } from '../api/freeCourses';

export type DraftAccessFailure = 'forbidden' | 'changed';

export function useBasicQuizDraft(course: string, owner: string, quiz: ReadyQuiz,
  onAccessFailure: (reason: DraftAccessFailure) => void) {
  const baseline = shallowRef(quiz.draft);
  const draft = shallowRef(quiz.draft);
  const state = shallowRef<'idle' | 'saving' | 'saved' | 'error' | 'conflict'>('idle');
  const conflict = shallowRef<QuizDraft>();
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let operation: { snapshot: QuizDraft; key: string } | undefined;
  let inFlight: Promise<boolean> | undefined;
  let stopped = false;

  const content = (value: QuizDraft) => JSON.stringify(quizDraftContent(value, quiz));
  const dirty = computed(() => content(draft.value) !== content(baseline.value));
  const unsaved = computed(() => dirty.value || state.value === 'saving' || state.value === 'error' || state.value === 'conflict');

  function requestSignal() {
    return AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
  }

  function stop(reason: DraftAccessFailure) {
    stopped = true;
    operation = undefined;
    conflict.value = undefined;
    clearTimeout(timer);
    controller.abort();
    onAccessFailure(reason);
  }

  function checkAccess(error: unknown) {
    if (error instanceof FreeCourseError || error instanceof SessionError) {
      if ([401, 403, 404].includes(error.status)) {
        stop('forbidden');
        return true;
      }
      if (error instanceof FreeCourseError && ['STALE_VERSION', 'ALREADY_SUBMITTED'].includes(error.code)) {
        stop('changed');
        return true;
      }
    }
    return false;
  }

  async function inspectConflict() {
    const current = await readBasicQuiz(course, requestSignal());
    if (stopped) return;
    if (current.state !== 'ready' || current.version !== quiz.version || current.paper !== quiz.paper
      || current.generation !== quiz.generation) {
      stop('changed');
      return;
    }
    if (current.draft.revision < baseline.value.revision) throw new FreeCourseError(502, 'STALE_RESPONSE');
    conflict.value = current.draft;
    state.value = 'conflict';
  }

  async function save(): Promise<boolean> {
    if (stopped || conflict.value) return false;
    try {
      while (!stopped && (dirty.value || operation)) {
        state.value = 'saving';
        const identity = await readSession(requestSignal());
        if (stopped) return false;
        if (identity.owner !== owner) {
          stop('forbidden');
          return false;
        }
        operation ??= { snapshot: { ...draft.value, revision: baseline.value.revision }, key: crypto.randomUUID() };
        const saved = await saveBasicQuizDraft(course, quiz, operation.snapshot, identity.csrf, operation.key, requestSignal());
        if (stopped) return false;
        baseline.value = saved;
        operation = undefined;
        state.value = 'saved';
      }
      return !stopped;
    } catch (error) {
      if (stopped || checkAccess(error)) return false;
      if (error instanceof FreeCourseError && error.code === 'DRAFT_CONFLICT') {
        // Keep the original command until a read confirms what the other tab saved.
        try {
          await inspectConflict();
          if (conflict.value) operation = undefined;
          return false;
        } catch (inspection) {
          if (stopped || checkAccess(inspection)) return false;
        }
      }
      state.value = 'error';
      return false;
    }
  }

  function flush() {
    clearTimeout(timer);
    inFlight ??= save().finally(() => { inFlight = undefined; });
    return inFlight;
  }

  function resolveConflict(useRemote: boolean) {
    const remote = conflict.value;
    if (!remote) return;
    if (useRemote) draft.value = remote;
    baseline.value = remote;
    conflict.value = undefined;
    state.value = 'idle';
    if (!useRemote) void flush();
  }

  watch(draft, () => {
    clearTimeout(timer);
    if (!stopped && (state.value === 'idle' || state.value === 'saved') && dirty.value) timer = setTimeout(flush, 450);
  });

  onBeforeUnmount(() => {
    stopped = true;
    clearTimeout(timer);
    controller.abort();
  });

  return { draft, state, dirty, unsaved, flush, resolveConflict, revision: computed(() => baseline.value.revision) };
}
