// This script runs only in the opaque-origin code lab Worker.
(() => {
  const send = self.postMessage.bind(self);
  const stringify = String;
  const MAX_OUTPUT = 16384;
  let transcript = '';
  let overflow = false;
  const output = value => {
    if (overflow) throw new Error('Output limit');
    const text = stringify(value);
    if (transcript.length + text.length > MAX_OUTPUT) {
      overflow = true;
      send({ type: 'limit' });
      throw new Error('Output limit');
    }
    transcript += text;
  };

  function pythonOutput() {
    const decoder = new TextDecoder('utf-8', { ignoreBOM: true });
    return {
      write(buffer) {
        output(decoder.decode(buffer, { stream: true }));
        return buffer.length;
      },
      finish() {
        output(decoder.decode());
      },
    };
  }

  // Remove capabilities from their defining prototypes as well as the global
  // object. The opaque origin and inherited CSP provide independent barriers.
  function disable(object, names) {
    for (const name of names) {
      for (let owner = object; owner; owner = Object.getPrototypeOf(owner)) {
        if (!Object.prototype.hasOwnProperty.call(owner, name)) continue;
        Object.defineProperty(owner, name, { value: undefined, writable: false, configurable: false });
      }
      Object.defineProperty(object, name, { value: undefined, writable: false, configurable: false });
    }
  }

  self.onmessage = async ({ data }) => {
    self.onmessage = null;
    const { language, source, input, resources } = data;
    let run;
    try {
      let python;
      if (language === 'python') {
        const files = new Map(resources);
        const indexURL = 'https://code-lab.invalid/';
        // Only the three immutable, already bundled files can be resolved.
        self.fetch = async url => {
          const name = stringify(url).replace(indexURL, '');
          if (!files.has(name)) throw new Error('Resource unavailable');
          return new Response(files.get(name), {
            headers: { 'Content-Type': name.endsWith('.wasm') ? 'application/wasm' : 'application/octet-stream' },
          });
        };
        python = await loadPyodide({
          indexURL,
          env: { PYTHONUNBUFFERED: '1' },
          stdout: text => output(text + '\n'),
          stderr: text => output(text + '\n'),
        });
        files.clear();
      }
      disable(self, ['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource', 'WebTransport',
        'RTCPeerConnection', 'webkitRTCPeerConnection', 'Worker', 'SharedWorker', 'importScripts',
        'indexedDB', 'caches', 'localStorage', 'sessionStorage', 'BroadcastChannel', 'postMessage']);
      disable(navigator, ['storage', 'serviceWorker', 'locks', 'credentials', 'sendBeacon']);
      // No host paths, network bridges, or additional packages are supplied.
      self.console = Object.freeze({ log: (...values) => output(values.map(stringify).join(' ') + '\n'),
        info: (...values) => output(values.map(stringify).join(' ') + '\n'),
        warn: (...values) => output(values.map(stringify).join(' ') + '\n'),
        error: (...values) => output(values.map(stringify).join(' ') + '\n') });
      if (python) {
        // Pyodide's batched callbacks deliver lines. Capture bytes so partial
        // lines count toward the shared limit before a case can pass.
        const stdout = pythonOutput();
        const stderr = pythonOutput();
        python.setStdout({ write: stdout.write });
        python.setStderr({ write: stderr.write });
        const flush = python.runPython(
          'import sys\nlambda stdout=sys.stdout.flush, stderr=sys.stderr.flush: stdout() or stderr()'
        );
        run = async () => {
          try {
            python.globals.set('__edumind_input', input);
            await python.runPythonAsync(source);
            // Reject non-scalar values without exposing Python object handles.
            return await python.runPythonAsync(
              "import inspect as __edumind_inspect\n" +
              "__edumind_signature = __edumind_inspect.signature(solution)\n" +
              "if len(__edumind_signature.parameters) != 1: raise TypeError('Expected one input parameter')\n" +
              "__edumind_value = solution(__edumind_input)\n" +
              "if type(__edumind_value) not in (str, int, float, bool): raise TypeError('Expected a scalar return value')\n" +
              "str(__edumind_value)"
            );
          } finally {
            if (!overflow) {
              flush();
              stdout.finish();
              stderr.finish();
            }
          }
        };
      } else {
        run = () => {
          const solution = new Function(source + '\n;return solution;')();
          if (typeof solution !== 'function' || solution.length !== 1) throw new TypeError('Expected solution(input)');
          const value = solution(input);
          if (!['string', 'number', 'boolean'].includes(typeof value)) throw new TypeError('Expected a scalar return value');
          return stringify(value);
        };
      }
    } catch {
      send({ type: 'unavailable' });
      return;
    }
    send({ type: 'ready' });
    try {
      const value = await run();
      if (overflow || value.length + transcript.length > MAX_OUTPUT) send({ type: 'limit' });
      else send({ type: 'result', text: value, output: transcript });
    } catch (error) {
      if (overflow) return;
      const message = stringify(error);
      const syntax = error instanceof SyntaxError || (language === 'python'
        && ['SyntaxError', 'IndentationError', 'TabError'].includes(error?.type));
      send({ type: 'error', syntax, text: message.slice(0, MAX_OUTPUT), output: transcript });
    }
  };
})();
