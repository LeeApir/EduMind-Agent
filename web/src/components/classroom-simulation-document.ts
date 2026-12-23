import { defaultTreeAdapter as tree, html, parse, serialize } from 'parse5';
import { inlineModule, checkImportMap, type ThreeBundle } from '../three-runtime/playback';
import type { DefaultTreeAdapterTypes } from 'parse5';

type Element = DefaultTreeAdapterTypes.Element;
const blockedTags = new Set(['base', 'link', 'frame', 'iframe', 'object', 'embed', 'portal', 'fencedframe']);
const inlineScript = /^(?:|module|(?:application|text)\/(?:java|ecma)script)$/i;

function meta(attrs: Record<string, string>) {
  return tree.createElement('meta', html.NS.HTML, Object.entries(attrs).map(([name, value]) => ({ name, value })));
}

export function simulationDocument(source: string, nonce: string, sceneId: string, guard = '', game = false, three?: ThreeBundle) {
  // Previously saved model responses may still include a Markdown wrapper.
  const wrapped = !source.trimStart().startsWith('<')
    && source.match(/^[\t ]*```(?:html)?[\t ]*\r?\n([\s\S]*?)\r?\n[\t ]*```[\t ]*$/im);
  const document = parse(wrapped ? wrapped[1]! : source);
  const root = document.childNodes.find((node): node is Element => tree.isElementNode(node) && node.tagName === 'html')!;
  const head = root.childNodes.find((node): node is Element => tree.isElementNode(node) && node.tagName === 'head')!;
  const pending: DefaultTreeAdapterTypes.ChildNode[] = [root];
  while (pending.length) {
    const node = pending.pop()!;
    if (!tree.isElementNode(node)) continue;
    const { tagName, attrs } = node;
    const has = (name: string) => attrs.some(attr => attr.name === name);
    if (blockedTags.has(tagName) || (tagName === 'meta' && has('http-equiv'))
      || (tagName === 'script' && (has('src') || node.namespaceURI !== html.NS.HTML))) {
      tree.detachNode(node);
      continue;
    }
    node.attrs = attrs.filter(({ name, value }) => name !== 'nonce' && name !== 'ping' && name !== 'srcset' && name !== 'action' && name !== 'formaction'
      && !(['href', 'src'].includes(name) && !value.startsWith('data:image/') && !value.startsWith('#')));
    if (three && tagName === 'script') {
      const type = attrs.find(attr => attr.name === 'type')?.value;
      if (type === 'importmap') {
        try { checkImportMap(node); } catch {
          return simulationDocument('<html></html>', nonce, sceneId,
            guard + "\nwindow.dispatchEvent(new Event('edumind-three-unavailable'));", true);
        }
        tree.detachNode(node);
        continue;
      }
      if (type === 'module') {
        let code;
        try { code = inlineModule(node); } catch {
          return simulationDocument('<html></html>', nonce, sceneId,
            guard + "\nwindow.dispatchEvent(new Event('edumind-three-unavailable'));", true);
        }
        node.childNodes = [];
        tree.insertText(node, code);
      }
    }
    if (tagName === 'script' && inlineScript.test(attrs.find(attr => attr.name === 'type')?.value.trim() ?? '')) {
      node.attrs.push({ name: 'nonce', value: nonce });
    }
    for (const child of node.childNodes) pending.push(child);
  }

  const bootstrap = tree.createElement('script', html.NS.HTML, [{ name: 'nonce', value: nonce }]);
  const expected = JSON.stringify(sceneId).replaceAll('<', '\\u003c');
  tree.insertText(bootstrap, `
    ${guard}
    ${game || three ? "window.navigation?.addEventListener('navigate', event => event.preventDefault());" : ''}
    // WebRTC transports are outside connect-src.
    for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection']) {
      Object.defineProperty(window, name, { value: undefined, writable: false, configurable: false });
    }
    window.addEventListener('message', event => {
      if (event.source !== parent || event.data?.widgetSceneId !== ${expected}) event.stopImmediatePropagation();
    }, true);
  `);
  const prefix = [
    meta({ 'http-equiv': 'Content-Security-Policy', content: [
      "worker-src 'none'", "connect-src 'none'", "default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'",
      'img-src data:', "base-uri 'none'", "form-action 'none'", "frame-src 'none'",
    ].join('; ') }),
    meta({ name: 'referrer', content: 'no-referrer' }),
    meta({ 'http-equiv': 'x-dns-prefetch-control', content: 'off' }),
    bootstrap,
  ];
  if (three) {
    const library = tree.createElement('script', html.NS.HTML, [{ name: 'nonce', value: nonce }]);
    tree.insertText(library, three.source);
    prefix.push(library);
  }
  const first = head.childNodes[0];
  for (const node of prefix) {
    if (first) tree.insertBefore(head, node, first);
    else tree.appendChild(head, node);
  }
  return serialize(document);
}
