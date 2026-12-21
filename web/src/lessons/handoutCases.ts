import type { ClassroomScene, ClassroomWidgetData, GeneratedClassroom } from '../api/freeCourses';
import { completeCElement, plainText } from './sceneText';

type Block = { text: string; source: string; code?: boolean };
type Simulation = Extract<ClassroomWidgetData, { kind: 'simulation' | 'simulation_html' }>;
function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object';
}
function simulation(data: Simulation, actions: unknown[]): Block[] {
  const variables = data.variables ?? [];
  const values = new Map(variables.map(v => [v.name, v.default]));
  const comparison = data.kind === 'simulation' ? data.comparison : undefined;
  const choice = variables.find(v => v.name === comparison?.choice);
  const amount = variables.find(v => v.name === comparison?.input);
  const blocks: Block[] = [];
  function describe(source: string) {
    const labels = variables.map(v => {
      const value = values.get(v.name);
      const label = 'options' in v ? v.options.find(o => o.value === value)?.label : value + ' ' + (v.unit ?? '');
      return v.label + ' ' + label;
    });
    if (labels.length) blocks.push({ source, text: labels.join('，') });
  }
  if (!comparison || !choice || !('options' in choice) || !amount || !('min' in amount)
    || comparison.rates.length !== choice.options.length) {
    describe('data.variables');
    blocks.push({ source: 'data', text: '本幕没有可核对的结构化计算结果。请在课堂演示中观察变化。' });
    return blocks;
  }
  const seen = new Set<string>();
  function snapshot(source: string) {
    if (!comparison || !choice || !('options' in choice) || !amount) return;
    const value = values.get(amount.name);
    const key = JSON.stringify([...values].filter(([name]) => name !== choice.name));
    if (seen.has(key) || typeof value !== 'number') return;
    seen.add(key);
    describe(source);
    const totals = comparison.rates.map(rate => value * rate);
    const rows = choice.options.map((option, i) =>
      `${option.label}：${value} × ${comparison.rates[i]} = ${totals[i]} ${comparison.unit}`);
    blocks.push({ source: 'data.comparison', text: rows.join('\n') });
    if (totals.length === 2 && totals[1]! > 0) {
      const ratio = Number((totals[0]! / totals[1]!).toPrecision(4));
      blocks.push({ source, text: `在这些条件下，第一项与第二项的示意总量之比约为 ${ratio} ∶ 1。` });
    }
  }
  for (const action of actions) {
    if (!record(action) || action.type !== 'widget_setState' || !record(action.state)) continue;
    for (const [name, value] of Object.entries(action.state)) {
      if (values.has(name) && (typeof value === 'number' || typeof value === 'string')) values.set(name, value);
    }
    snapshot(String(action.id));
  }
  if (!seen.size) snapshot('data.variables');
  const excluded = variables.filter(v => v !== choice && v !== amount).map(v => v.label);
  blocks.push({ source: 'data.comparison', text: `时间轴按「${amount.label} × 各选项费率」计算示意总量，不能当作单次实测值。`
    + (excluded.length ? `画面公式未计入${excluded.join('、')}，讲稿提及的额外影响无法由此验证。` : '') });
  return blocks;
}

function material(scene: ClassroomScene): Block[] {
  if (scene.type === 'interactive') {
    const data = scene.content.data;
    if (data.kind === 'head_insertion') {
      const chain = ['NULL'];
      const steps = data.values.map((value, i) => {
        const previous = chain[0];
        chain.unshift(String(value));
        return { source: 'data.values.' + i, text: `插入 ${value} 时，先执行 node->next = head，接到 ${previous}。再执行 head = node，得到 ${chain.join(' → ')}。` };
      });
      return [...steps, { source: 'data.values', text: '每次先接上旧链，原有节点仍可到达。若先覆盖唯一入口，再取当前 head 作为后继，新节点会指向自己。' }];
    }
    if (data.kind === 'diagram') {
      const names = new Map(data.nodes.map(node => [node.id, node.label]));
      return data.revealOrder.flatMap(id => {
        const node = data.nodes.find(n => n.id === id);
        if (!node) return [];
        const edges = data.edges.filter(e => e.from === id).map(e => e.label + ' → ' + names.get(e.to));
        return [{ source: id, text: [node.label, node.details, ...edges].filter(Boolean).join(' · ') }];
      });
    }
    return simulation(data, scene.actions);
  }
  if (scene.type !== 'slide') return [];
  const blocks: Block[] = [];
  for (const element of scene.content.canvas.elements) {
    const item = completeCElement(element);
    if (!record(item)) continue;
    const source = String(item.id);
    if (item.type === 'code' && Array.isArray(item.lines)) {
      const text = item.lines.map(line => line.content).join('\n');
      blocks.push({ source, text, code: true });
      // Describe only the simple C assignment/return pattern visible in the source.
      const fn = /\b(\w+)\s*\([^()]*\)\s*\{[^{}]*?\b(\w+)->(\w+)\s*=\s*(\w+)\s*;\s*(?:\/\/[^\n]*\n\s*)?return\s+\2\s*;/.exec(text);
      if (fn) {
        const [, name, node, field, old] = fn;
        const calls = [...text.matchAll(/\b(\w+)\s*=\s*(\w+)\s*\(\s*\1\s*,[^;]*?\)\s*;/g)]
          .filter(call => call[2] === name && call[1] === old);
        if (calls.length) blocks.push({ source, text: `在 ${name} 中，${node}->${field} 保存传入的 ${old}，函数随后返回 ${node}。调用处用返回值更新 ${old}，因此下一次调用能接上前一次的结果。` });
      }
    } else if (item.type === 'text' && typeof item.content === 'string') {
      const text = plainText(item.content);
      if (text && text !== scene.title) blocks.push({ source, text });
    }
  }
  if (!blocks.some(block => block.code)) {
    for (const action of scene.actions) {
      if (record(action) && action.type === 'speech' && typeof action.text === 'string') {
        blocks.push({ source: String(action.id), text: action.text });
      }
    }
  } else {
    blocks.unshift({ source: 'canvas', text: '以下按课件原文列出。对照函数的返回值和调用处的赋值检查状态变化，步骤说明与源码分开阅读。' });
  }
  return blocks;
}

export function caseFor(course: string, artifact: GeneratedClassroom | null | undefined, id: string) {
  const plan = artifact?.outlines?.find(o => o.id === id);
  const scene = plan && artifact?.scenes?.[plan.order - 1];
  if (!scene || scene.stageId !== course || scene.outlineId !== id || scene.type !== plan.type
    || scene.order !== plan.order || scene.type === 'quiz'
    || (scene.type === 'interactive' && scene.content.widgetType !== plan.widget_type)) return;
  return { id: scene.id, order: scene.order, title: scene.title, blocks: material(scene) };
}
