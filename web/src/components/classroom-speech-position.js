// Inside the sandbox, use the same pause gate and clock as the caption sequencer.
async function edumindSpeech(action, context, duration, wait) {
  const { gate, signal } = context;
  let elapsed = 0;
  if (edumindResume?.id === action.id) {
    elapsed = Math.min(edumindResume.elapsed, Math.max(0, duration - 1));
    edumindResume = null;
    edumindController.pause();
  }
  let since = performance.now();
  let playing = !gate.paused;
  function report() {
    const now = performance.now();
    if (playing) elapsed += now - since;
    since = now;
    playing = !gate.paused;
    edumindNotify('edumind:speech', { id: action.id, elapsed });
  }
  const unsubscribe = gate.subscribe(report);
  const timer = setInterval(report, 500);
  const remaining = duration - elapsed;
  report();
  try {
    await wait(remaining, context);
  } finally {
    clearInterval(timer);
    unsubscribe();
  }
}
