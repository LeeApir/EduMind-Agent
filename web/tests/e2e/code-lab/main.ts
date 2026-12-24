import { createApp, h, ref } from 'vue';
import CodeLabEditor from '../../../src/components/CodeLabEditor.vue';
import type { CodeLanguage } from '../../../src/code-lab/localRunner';

const language = ref<CodeLanguage>('javascript');
const starters = {
  javascript: "let calls = 0;\nfunction solution(input) { return ++calls === 1 ? input.toUpperCase() : 'state leaked'; }",
  python: "calls = 0\ndef solution(input):\n    global calls\n    calls += 1\n    return input.upper() if calls == 1 else 'state leaked'",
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
