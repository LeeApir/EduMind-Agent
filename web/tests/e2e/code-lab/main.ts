import { createApp, h, ref } from 'vue';
import CodeLabEditor from '../../../src/components/CodeLabEditor.vue';
import type { CodeLanguage } from '../../../src/code-lab/localRunner';

const language = ref<CodeLanguage>('javascript');
const starters = {
  javascript: 'function solution(input) { return input.toUpperCase(); }',
  python: 'def solution(input):\n    return input.upper()',
};
const tests = [
  { id: 'a', description: '普通输入', input: 'one', expected: 'ONE' },
  { id: 'b', description: '空输入', input: '', expected: '' },
];
createApp(() => h('main', [
  ...(['javascript', 'python'] as const).map(value =>
    h('button', { onClick: () => { language.value = value; } }, value)),
  h(CodeLabEditor, { key: language.value, language: language.value, starterCode: starters[language.value],
    tests, hints: [], description: '', enabled: true }),
])).mount('#app');
