import type { ClassroomScene, GeneratedClassroom } from '../api/freeCourses';
import { simulationStates, type Simulation } from './simulationStates';
import { completeCElement, plainText } from './sceneText';

type Block = { text: string; source: string; code?: boolean };
function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object';
}
function simulation(data: Simulation, actions: unknown[]): Block[] {
  const variables = data.variables ?? [];
  const steps = simulationStates(data, actions);
  const comparison = data.kind === 'simulation' ? data.comparison : undefined;
  const choice = variables.find(v => v.name === comparison?.choice);
  const amount = variables.find(v => v.name === comparison?.input);
  const blocks: Block[] = [];
  function describe({ source, values }: typeof steps[number], index: number) {
    const labels = variables.map(v => {
      const value = values[v.name];
      const label = 'options' in v ? v.options.find(o => o.value === value)?.label : value + ' ' + (v.unit ?? '');
      return v.label + ' ' + label;
    });
    if (labels.length) blocks.push({ source, text: (index ? `教师演示 ${index}：` : '初始条件：') + labels.join('，') });
  }
  if (!comparison || !choice || !('options' in choice) || !amount || !('min' in amount)
    || comparison.rates.length !== choice.options.length) {
    steps.forEach(describe);
    blocks.push({ source: 'data', text: '本幕没有可核对的结构化计算结果。请在课堂演示中观察变化。' });
    return blocks;
  }
  for (const [index, step] of steps.entries()) {
    describe(step, index);
    const { source, values } = step;
    const value = values[amount.name];
    if (typeof value !== 'number') continue;
    const totals = comparison.rates.map(rate => value * rate);
    const rows = choice.options.map((option, i) =>
      `${option.label}：${value} × ${comparison.rates[i]} = ${totals[i]} ${comparison.unit}`);
    blocks.push({ source: 'data.comparison', text: rows.join('\n') });
    if (totals.length === 2 && totals[1]! > 0) {
      const ratio = Number((totals[0]! / totals[1]!).toPrecision(4));
      blocks.push({ source, text: `在这些条件下，第一项与第二项的示意总量之比约为 ${ratio} ∶ 1。` });
    }
  }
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
    if (data.kind === 'widget_html' && data.messageProfile === 'game-v1') return [
      { source: 'data.config.description', text: data.config.description },
      { source: 'data.config.gameConfig.successCondition', text: data.config.gameConfig.successCondition },
    ];
    if (data.kind === 'widget_html' && data.messageProfile === 'skill-v1') return [
      { source: 'data.config.task', text: data.config.task },
      ...data.config.steps.map(step => ({ source: step.id, text: step.description })),
      { source: 'data.config.successCriteria', text: data.config.successCriteria.join('；') },
    ];
    if (data.kind === 'widget_html' && data.messageProfile === 'three-v1') return [
      { source: 'data.config.description', text: data.config.description },
    ];
    if (data.kind === 'diagram' || data.kind === 'widget_html') {
      const diagram = data.kind === 'diagram' ? data : data.config;
      if (!diagram) return [];
      const names = new Map(diagram.nodes.map(node => [node.id, node.label]));
      return diagram.revealOrder.flatMap(id => {
        const node = diagram.nodes.find(n => n.id === id);
        if (!node) return [];
        const edges = diagram.edges.filter(e => e.from === id).map(e => e.label + ' → ' + names.get(e.to));
        return [{ source: id, text: [node.label, node.details, ...edges].filter(Boolean).join(' · ') }];
      });
    }
    if (data.kind === 'code_lab') return [
      { source: 'data.description', text: data.description },
      { source: 'data.starterCode', text: data.starterCode, code: true },
    ];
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
