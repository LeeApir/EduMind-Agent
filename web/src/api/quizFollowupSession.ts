import { onScopeDispose, ref, shallowRef, watch } from 'vue';
import { readSession, SessionError } from './auth';
import {
  followupPath, FollowupError, requestFollowup,
  type FollowupCommand, type FollowupIdentity, type FollowupKind, type FollowupSource, type FollowupState,
} from './quizFollowup';

export function useQuizFollowup(options: {
  source: () => FollowupSource;
  kind: () => FollowupKind;
  identity: () => FollowupIdentity | undefined;
  clearInput: () => void;
  invalid: () => void;
}) {
  const state = shallowRef<FollowupState>();
  const pending = shallowRef<FollowupCommand>();
  const opened = ref(false);
  const busy = ref(false);
  const notice = ref('');
  const blocked = ref(false);
  const invalidAnswer = ref(false);
  let uncertainGeneration: number | undefined;
  let opening = 0;
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const scope = () => {
    const identity = options.identity();
    const source = options.source();
    return identity ? JSON.stringify([identity.owner, identity.guest, followupPath(source, options.kind()),
      source.course_version, source.paper_id, source.version]) : '';
  };

  function cancel() {
    clearTimeout(timer);
    controller?.abort();
    controller = undefined;
    busy.value = false;
  }
  function close() {
    opening += 1;
    cancel();
    opened.value = false;
    notice.value = '';
    invalidAnswer.value = false;
    options.clearInput();
  }
  function reset() {
    close();
    state.value = undefined;
    pending.value = undefined;
    blocked.value = false;
    uncertainGeneration = undefined;
  }
  watch(scope, reset, {flush: 'sync'});
  onScopeDispose(reset);

  function schedule() {
    clearTimeout(timer);
    if (opened.value && state.value?.state === 'running' && !notice.value && !document.hidden) {
      timer = setTimeout(() => void refresh(), 1200);
    }
  }
  function accept(value: FollowupState) {
    if (uncertainGeneration !== undefined) {
      // A stale read of the generation we tried to advance cannot authorize another POST.
      if (value.generation < uncertainGeneration || (value.generation === uncertainGeneration
        && (value.state === 'idle' || value.state === 'failed' || value.state === 'running'))) return;
      uncertainGeneration = undefined;
    }
    const previous = state.value;
    if (previous && (value.generation < previous.generation || (
      value.generation === previous.generation && (
        (previous.state === 'failed' && value.state === 'running')
        || (previous.state === 'unknown' && value.state === 'running')
        || (previous.state === 'submitted' && value.state !== 'submitted')
        || (previous.state === 'ready' && value.state !== 'submitted' && value.state !== 'ready')
      )
    ))) return;
    if (previous && value.generation !== previous.generation) options.clearInput();
    state.value = value;
    if (pending.value && (pending.value.generation !== value.generation || value.state === 'submitted'
      || value.state === 'unknown' || value.state === 'running')) {
      pending.value = undefined;
    }
  }
  function accessLost() {
    reset();
    blocked.value = true;
    options.invalid();
  }
  function denied(error: unknown) {
    return (error instanceof FollowupError || error instanceof SessionError) && [401, 403, 404].includes(error.status);
  }
  async function run(action: (
    source: FollowupSource, kind: FollowupKind, signal: AbortSignal,
    active: () => boolean, identity: FollowupIdentity,
  ) => Promise<void>) {
    const identity = options.identity();
    if (!identity || identity.guest || busy.value || blocked.value) return;
    clearTimeout(timer);
    const operation = new AbortController();
    controller = operation;
    const key = scope();
    const active = () => !operation.signal.aborted && key === scope();
    busy.value = true;
    notice.value = '';
    invalidAnswer.value = false;
    try {
      await action({...options.source()}, options.kind(),
        AbortSignal.any([operation.signal, AbortSignal.timeout(15000)]), active, identity);
    } catch (error) {
      if (!active()) return;
      if (denied(error)) accessLost();
      else if (error instanceof FollowupError && error.code === 'GENERATION_DISABLED') {
        notice.value = '当前无法发起生成。';
      } else if (error instanceof FollowupError && error.code === 'NOT_ELIGIBLE') {
        notice.value = '本题暂无可用的生成内容。';
      } else notice.value = '暂时无法确认状态，请重新读取。';
    } finally {
      if (controller === operation) {
        controller = undefined;
        busy.value = false;
        schedule();
      }
    }
  }

  async function refresh() {
    let fresh: FollowupState | undefined;
    await run(async (source, kind, signal, active) => {
      const result = await requestFollowup(source, kind, signal);
      if (!active()) return;
      accept(result);
      fresh = result;
      if (kind === 'explanation' && result.state === 'idle' && pending.value) {
        notice.value = '上次生成结果尚待核实，请重新读取。';
      }
    });
    return fresh;
  }

  function write(command: FollowupCommand) {
    return run(async (source, kind, signal, active, identity) => {
      const session = await readSession(signal);
      if (!active()) return;
      if (session.owner !== identity.owner || session.guest) {
        accessLost();
        return;
      }
      pending.value = command;
      try {
        const result = await requestFollowup(source, kind, signal, {command, csrf: session.csrf});
        if (active()) accept(result);
      } catch (error) {
        if (!active()) return;
        if (denied(error)) throw error;
        if (error instanceof FollowupError && (error.status === 409 || error.status === 422)) {
          pending.value = undefined;
          if (error.code === 'STALE_VERSION') {
            accessLost();
            return;
          }
          if (error.code === 'UNKNOWN_DISPATCH') {
            uncertainGeneration = state.value?.generation ?? command.generation;
            state.value = {state: 'unknown', generation: uncertainGeneration};
          }
          const result = await requestFollowup(source, kind, signal);
          if (!active()) return;
          accept(result);
          if (error.code === 'GENERATION_DISABLED') notice.value = '当前无法发起生成。';
          if (error.status === 422) {
            invalidAnswer.value = true;
            notice.value = '未能提交，请检查作答。';
          }
        } else {
          try {
            const result = await requestFollowup(source, kind, signal);
            if (!active()) return;
            accept(result);
          } catch (failure) {
            if (denied(failure)) throw failure;
          }
          if (active() && pending.value) notice.value = command.answer
            ? '未能确认提交结果，可用原请求重试。' : '上次生成结果尚待核实，请重新读取。';
        }
      }
    });
  }

  function start() {
    const current = state.value;
    if (busy.value || !opened.value || !current || (current.state !== 'idle' && !(current.state === 'failed' && current.retryable))) return;
    return write(pending.value ?? {generation: current.generation, key: crypto.randomUUID()});
  }
  async function show() {
    if (opened.value || blocked.value) return;
    cancel();
    opened.value = true;
    const requestOpening = ++opening;
    const fresh = await refresh();
    if (requestOpening === opening && opened.value && fresh?.state === 'idle'
      && state.value?.state === 'idle' && !notice.value && !pending.value) await start();
  }

  function submit(answer: NonNullable<FollowupCommand['answer']>) {
    const current = state.value;
    if (busy.value || !opened.value || current?.state !== 'ready' || !('question' in current)) return;
    return write(pending.value ?? {generation: current.generation, key: crypto.randomUUID(), answer});
  }

  function visible() {
    if (!document.hidden && opened.value && state.value?.state === 'running' && !notice.value) void refresh();
  }
  document.addEventListener('visibilitychange', visible);
  onScopeDispose(() => document.removeEventListener('visibilitychange', visible));

  return {state, pending, opened, busy, notice, invalidAnswer, blocked, show, close, start, submit, refresh};
}
