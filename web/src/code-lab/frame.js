// Trusted bootstrap in a sandboxed iframe, never in the courseware document.
(() => {
  let worker;
  let url;
  const token = document.currentScript.dataset.token;
  const send = message => parent.postMessage({ token, ...message }, '*');
  function dispose() {
    worker?.terminate();
    if (url) URL.revokeObjectURL(url);
    worker = undefined;
    url = undefined;
  }
  addEventListener('message', event => {
    if (event.source !== parent || event.data?.token !== token) return;
    if (event.data.stop) { dispose(); return; }
    if (worker) return;
    const { script, payload } = event.data;
    try {
      url = URL.createObjectURL(new Blob([script], { type: 'text/javascript' }));
      worker = new Worker(url);
      worker.onmessage = event => send(event.data);
      worker.onerror = () => send({ type: 'unavailable' });
      worker.postMessage(payload);
    } catch {
      send({ type: 'unavailable' });
      dispose();
    }
  });
  addEventListener('pagehide', dispose);
  send({ type: 'frame-ready' });
})();
