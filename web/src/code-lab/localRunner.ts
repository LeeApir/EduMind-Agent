import workerScript from './worker.js?raw';
import frameScript from './frame.js?raw';
import pyodideURL from 'pyodide/pyodide.js?url';
import asmURL from 'pyodide/pyodide.asm.js?url';
import wasmURL from 'pyodide/pyodide.asm.wasm?url';
import stdlibURL from 'pyodide/python_stdlib.zip?url';
import lockURL from 'pyodide/pyodide-lock.json?url';

export type CodeLanguage = 'python' | 'javascript';
export type RunStatus = 'result' | 'syntax' | 'runtime' | 'timeout' | 'limit' | 'stopped' | 'unavailable';
export interface RunResult { status: RunStatus; text: string; output: string }
export interface PublicTest { id: string; input: string; expected: string; description: string }
export const OUTPUT_LIMIT = 16384;

async function localAsset(url: string, signal: AbortSignal) {
  const path = new URL(url, location.href);
  if (path.origin !== location.origin) throw new Error('Invalid runtime asset');
  const response = await fetch(path, { credentials: 'omit', signal, redirect: 'error' });
  if (!response.ok) throw new Error('Missing runtime asset');
  return response;
}

/** Single active worker, scoped to a mounted editor. No saved state or API. */
export class LocalRunner {
  private cancel?: () => void;

  stop() { this.cancel?.(); }

  run(language: CodeLanguage, source: string, input: string): Promise<RunResult> {
    this.stop();
    if (!globalThis.crypto?.randomUUID) return Promise.resolve({ status: 'unavailable', text: '', output: '' });
    return new Promise(resolve => {
      const token = crypto.randomUUID();
      const nonce = crypto.randomUUID();
      const abort = new AbortController();
      const frame = document.createElement('iframe');
      frame.hidden = true;
      frame.title = '本地编程运行环境';
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      let output = '';
      let settled = false;
      let timer = window.setTimeout(() => finish('unavailable'), 30000);
      const finish = (status: RunStatus, text = '') => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        abort.abort();
        window.removeEventListener('message', receive);
        // Ask the bootstrap to terminate and discard its owning context.
        frame.contentWindow?.postMessage({ token, stop: true }, '*');
        frame.remove();
        this.cancel = undefined;
        resolve({ status, text, output });
      };
      this.cancel = () => finish('stopped');

      let payload: { language: CodeLanguage; source: string; input: string; resources: [string, ArrayBuffer][] };
      let script = workerScript;
      const receive = (event: MessageEvent) => {
        if (settled || event.source !== frame.contentWindow || event.origin !== 'null' || event.data?.token !== token) return;
        const message = event.data;
        switch (message.type) {
          case 'frame-ready':
            frame.contentWindow?.postMessage({ token, script, payload }, '*');
            break;
          case 'ready':
            clearTimeout(timer);
            timer = window.setTimeout(() => finish('timeout'), 3000);
            break;
          case 'result':
          case 'error':
            if (typeof message.text !== 'string' || typeof message.output !== 'string'
              || message.output.length + message.text.length > OUTPUT_LIMIT) finish('limit');
            else {
              output = message.output;
              finish(message.type === 'result' ? 'result' : message.syntax ? 'syntax' : 'runtime', message.text);
            }
            break;
          case 'limit': finish('limit'); break;
          case 'unavailable': finish('unavailable'); break;
        }
      };
      const prepare = async () => {
        if (!['python', 'javascript'].includes(language) || source.length > 65536 || input.length > 65536) throw new Error('Invalid request');
        const resources: [string, ArrayBuffer][] = [];
        if (language === 'python') {
          const [loader, asm, wasm, stdlib, lock] = await Promise.all(
            [pyodideURL, asmURL, wasmURL, stdlibURL, lockURL].map(url => localAsset(url, abort.signal))
          );
          const [loaderText, asmText, wasmBytes, stdlibBytes, lockBytes] = await Promise.all([
            loader.text(), asm.text(), wasm.arrayBuffer(), stdlib.arrayBuffer(), lock.arrayBuffer(),
          ]);
          script = loaderText + '\n' + asmText + '\n' + workerScript;
          resources.push(['pyodide.asm.wasm', wasmBytes], ['python_stdlib.zip', stdlibBytes], ['pyodide-lock.json', lockBytes]);
        }
        if (settled) return;
        payload = { language, source, input, resources };
        window.addEventListener('message', receive);
        // A blob Worker inherits this policy. No network, external scripts,
        // nested frames, forms or objects. Only the trusted bootstrap has a nonce.
        frame.srcdoc = '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' +
          "default-src 'none'; script-src 'nonce-" + nonce + "' 'unsafe-eval'; worker-src blob:; connect-src 'none'; " +
          "base-uri 'none'; form-action 'none'; frame-src 'none'; object-src 'none'" +
          '"><script nonce="' + nonce + '" data-token="' + token + '">' + frameScript + '<\/script>';
        document.body.append(frame);
      };
      void prepare().catch(() => finish('unavailable'));
    });
  }
}
