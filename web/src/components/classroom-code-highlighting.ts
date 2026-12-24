import { createHighlighterCore } from 'shiki/core';
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript';
import c from 'shiki/langs/c.mjs';
import githubLight from 'shiki/themes/github-light.mjs';

const highlighter = createHighlighterCore({
  langs: [c],
  themes: [githubLight],
  engine: createJavaScriptRegexEngine(),
});

export async function highlightC(samples: string[]): Promise<[string, string][]> {
  const engine = await highlighter;
  return [...new Set(samples)].map(source => [
    source, engine.codeToHtml(source, { lang: 'c', theme: 'github-light' }),
  ]);
}
