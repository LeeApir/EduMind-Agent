import { createHash } from 'node:crypto';
import { parse as parseJavaScript } from 'acorn';
import { parse } from 'parse5';

export const codeLabProfile = 'code_lab/v1';
export const codeLabTargets = ['code-editor', 'code-input', 'code-tests', 'code-hints', 'code-output'];
export const codeLanguage = value => typeof value === 'string' && ['python', 'javascript'].includes(value.toLowerCase())
  ? value.toLowerCase() : null;
export const codeLabContract = `

EduMind uses only the unique widget-config JSON. Keep the original HTML and
config format. starterCode must define a synchronous solution with exactly one
required positional parameter, which receives the input unchanged as text.
Return a string, number or boolean. Each test input and expected value must be
a JSON string, including empty strings where applicable. Do not embed private
reference code in student-facing fields. Use def solution(input_text) for
Python or function solution(inputText) for JavaScript.
`;

function invalidConfig() {
  throw new Error('Invalid code lab configuration');
}

function text(value, max, empty = false) {
  return typeof value === 'string' && value.length <= max && (empty || Boolean(value.trim()));
}

function comparableText(value) {
  return value.replace(/\s+/gu, ' ').trim();
}

function configuration(html) {
  const pending = [parse(html)];
  let config;
  for (const node of pending) {
    pending.push(...(node.childNodes ?? []));
    if (node.content) pending.push(node.content);
    const attrs = new Map(node.attrs?.map(({ name, value }) => [name, value]));
    if (attrs.get('id') !== 'widget-config') continue;
    if (config || node.tagName !== 'script' || node.namespaceURI !== 'http://www.w3.org/1999/xhtml'
        || attrs.get('type')?.trim().toLowerCase() !== 'application/json' || attrs.has('src')) invalidConfig();
    try {
      config = JSON.parse(node.childNodes.map(({ value }) => value).join(''));
    } catch {
      invalidConfig();
    }
    if (!config || typeof config !== 'object' || Array.isArray(config)) invalidConfig();
  }
  if (!config) invalidConfig();
  return config;
}

function javascriptSignature(source) {
  let program;
  try {
    program = parseJavaScript(source, { ecmaVersion: 'latest' });
  } catch {
    invalidConfig();
  }
  const matches = program.body.filter(node => node.type === 'FunctionDeclaration' && node.id.name === 'solution');
  const [fn] = matches;
  if (matches.length !== 1 || fn.async || fn.generator
    || fn.params.length !== 1 || fn.params[0].type !== 'Identifier') invalidConfig();
}

export function readCodeLab(response, outline) {
  const html = response.match(/^\s*```(?:html)?[ \t]*\r?\n([\s\S]*?)\r?\n[ \t]*```\s*$/i)?.[1] ?? response;
  const config = configuration(html);
  const language = codeLanguage(config.language);
  const { description, starterCode, testCases: tests, hints, solution } = config;
  if (config.type !== 'code' || !language || language !== codeLanguage(outline.widgetOutline?.language)
      || !text(description, 2000) || !text(starterCode, 16384) || !text(solution, 16384)
      || !Array.isArray(hints) || hints.length > 8
      || hints.some(hint => !text(hint, 1000)) || !Array.isArray(tests) || tests.length < 1 || tests.length > 12
      || tests.some(test => !test || typeof test.id !== 'string' || !/^[A-Za-z0-9_-]{1,40}$/.test(test.id)
        || !text(test.input, 4096, true) || /[\r\n]/.test(test.input) || !text(test.expected, 4096, true)
        || !text(test.description, 200))
      || new Set(tests.map(test => test.id)).size !== tests.length) invalidConfig();
  if (language === 'javascript') javascriptSignature(starterCode);
  const publicTests = tests.map(({ id, input, expected, description }) => ({ id, input, expected, description }));
  const reference = comparableText(solution);
  // Check the actual student fields before passing any of them to the action generator.
  const publicText = [starterCode, description, ...hints, hints.join('\n'),
    ...publicTests.flatMap(test => Object.values(test))];
  if (publicText.some(value => comparableText(value).includes(reference))) invalidConfig();
  const sha256 = createHash('sha256').update(html).digest('hex');
  return {
    data: { kind: 'code_lab', version: 1, language, starterCode, description, hints, sha256,
      runtimeId: language === 'python' ? 'pyodide-0.27.7' : 'browser-js-v1',
      tests: publicTests },
    source: { html, solution },
  };
}
