import { AsyncLocalStorage } from 'node:async_hooks';

const upstream = new URL('./interactive-script-validator.js', import.meta.resolve('@openmaic/generation'));
const original = (await import(upstream)).findInteractiveScriptSyntaxFailure;
const diagram = new AsyncLocalStorage();

export function withDiagramAdmission(admit, generate) {
  return diagram.run(admit, generate);
}

// OM passes the extracted original here, before its playback post-processing.
export function findInteractiveScriptSyntaxFailure(html) {
  const admit = diagram.getStore();
  if (!admit) return original(html);
  admit(html);
  return null;
}
