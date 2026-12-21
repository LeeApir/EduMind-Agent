import type { ClassroomScene, ClassroomWidgetData } from '../api/freeCourses';

export type Simulation = Extract<ClassroomWidgetData, { kind: 'simulation' | 'simulation_html' }>;
type Values = Record<string, number | string>;
interface Snapshot {
  source: string;
  values: Values;
  changes: Values;
}

// Keep each admitted action atomic. Invalid partial updates must not contaminate
// the next teacher step. The initial conditions are not themselves a command.
export function simulationStates(data: Simulation, actions: unknown[]): Snapshot[] {
  const variables = new Map((data.variables ?? []).map(v => [v.name, v]));
  let values = Object.fromEntries([...variables].map(([name, v]) => [name, v.default]));
  const steps: Snapshot[] = [{ source: 'data.variables', values, changes: {} }];
  for (const action of actions) {
    if (!action || typeof action !== 'object' || !('type' in action) || action.type !== 'widget_setState'
      || !('id' in action) || typeof action.id !== 'string' || !action.id
      || !('state' in action) || !action.state || typeof action.state !== 'object' || Array.isArray(action.state)) continue;
    const pairs = Object.entries(action.state);
    if (!pairs.length || !pairs.every(([key, value]) => {
      const variable = variables.get(key);
      if (!variable) return false;
      if ('options' in variable) return variable.options.some(option => option.value === value);
      return typeof value === 'number' && Number.isFinite(value) && value >= variable.min && value <= variable.max;
    })) continue;
    const changes = Object.fromEntries(pairs);
    values = { ...values, ...changes };
    steps.push({ source: action.id, values, changes });
  }
  return steps;
}

// Rebuild only teacher-controlled fields. The fresh widget supplies its own
// initial state. Never replay speech, animations, or actions after the bookmark.
export function restoredSimulation(scene: ClassroomScene | undefined, index: number) {
  if (index <= 0 || scene?.type !== 'interactive' || scene.content.widgetType !== 'simulation') return;
  const data = scene.content.data;
  if (data.kind !== 'simulation' && data.kind !== 'simulation_html') return;
  const steps = simulationStates(data, scene.actions.slice(0, index));
  if (steps.length === 1) return;
  const state = Object.fromEntries(steps.flatMap(step => Object.entries(step.changes)));
  return { type: 'SET_WIDGET_STATE', widgetSceneId: scene.id, state };
}
