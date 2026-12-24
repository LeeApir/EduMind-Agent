export function plainText(markup: string) {
  // Decode the admitted rich text without mounting its elements.
  const template = document.createElement('template');
  template.innerHTML = markup;
  for (const line of template.content.querySelectorAll('br')) line.replaceWith('\n');
  for (const block of template.content.querySelectorAll('p, div, li, pre')) block.after('\n');
  return template.content.textContent?.trim() ?? '';
}

export function completeCElement(element: unknown) {
  if (!element || typeof element !== 'object' || !('type' in element) || element.type !== 'text'
    || !('content' in element) || typeof element.content !== 'string'
    || !/#\s*include\b/.test(element.content) || !/\bmain\s*\(/.test(element.content)) return element;
  const source = plainText(element.content);
  if (!/^#\s*include\s*<stdio\.h>/m.test(source) || !source.startsWith('#')
    || !/\bint\s+main\s*\(/.test(source) || !source.endsWith('}')) return element;
  const lines = source.split('\n');
  if (lines.length > 200 || lines.some(line => line.length > 2000)) return element;

  const { content: _markup, ...box } = element;
  return {
    ...box,
    type: 'code',
    language: 'c',
    showLineNumbers: true,
    fontSize: 14,
    lines: lines.map((content, index) => ({ id: `c-line-${index + 1}`, content })),
  };
}
