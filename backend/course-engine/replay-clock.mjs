// Only preloaded in offline replay children. Match nanoid's Web Crypto source.
import { webcrypto } from 'node:crypto';

let state = 115;
Math.random = () => {
  state = (Math.imul(1664525, state) + 1013904223) >>> 0;
  return state / 2 ** 32;
};
webcrypto.getRandomValues = buffer => {
  for (let i = 0; i < buffer.length; i++) buffer[i] = Math.floor(Math.random() * 256);
  return buffer;
};
globalThis.Date = class extends Date {
  static now() { return 1797811200000; }
  constructor(...args) { super(...(args.length ? args : [Date.now()])); }
};
