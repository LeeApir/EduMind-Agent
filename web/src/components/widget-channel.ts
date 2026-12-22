import type { ClassroomScene } from '../api/freeCourses';
import { restoredSimulation } from '../lessons/simulationStates';

const types = {
  widget_setState: 'SET_WIDGET_STATE', widget_annotation: 'ANNOTATE_ELEMENT',
  widget_highlight: 'HIGHLIGHT_ELEMENT', widget_reveal: 'REVEAL_ELEMENT',
};

function messages(scene: ClassroomScene, limit = scene.actions.length, restoring = false) {
  return scene.actions.slice(0, limit).flatMap(item => {
    const { type, id: _id, ...params } = item as { id: string; type: keyof typeof types };
    if (restoring && type !== 'widget_setState' && type !== 'widget_reveal') return [];
    return Object.hasOwn(types, type) ? [{ type: types[type], ...params, widgetSceneId: scene.id }] : [];
  });
}

export function restoreWidget(scene: ClassroomScene | undefined, index: number) {
  if (scene?.type !== 'interactive' || index <= 0) return [];
  const simulation = restoredSimulation(scene, index);
  if (scene.content.data.kind !== 'widget_html') return simulation ? [simulation] : [];
  return messages(scene, index, true);
}

export function widgetGuard(scene: ClassroomScene, restored: object[]) {
  const json = JSON.stringify([...messages(scene), ...restored]).replaceAll('<', '\\u003c');
  return `(() => {
    const expected = ${json}.map(item => JSON.stringify(item));
    const mount = '__EDUMIND_WIDGET_INSTANCE__';
    let last = 0;
    window.addEventListener('message', event => {
      const { instance, sequence, ...payload } = event.data ?? {};
      let valid = false;
      try {
        valid = event.source === parent && instance === mount && sequence === last + 1 &&
          expected.includes(JSON.stringify(payload));
      } catch {}
      if (!valid) event.stopImmediatePropagation();
      else last = sequence;
    }, true);
  })();`;
}

// A new mount gets a fresh identity. OM clears its pending queue on detach.
export function bindWidgetChannel(document: string) {
  const hooks = [
    ['widgets:r}){let n=(0,qy.useRef)(null)', 'widgets:r}){let mount=(0,qy.useMemo)(()=>crypto.getRandomValues(new Uint32Array(4)).join("-"),[e]);let n=(0,qy.useRef)(null)'],
    ['srcDoc:e,sandbox:uA', '"data-instance":mount,srcDoc:e.replace("__EDUMIND_WIDGET_INSTANCE__",mount),sandbox:uA'],
    ['this.frame=t;let a=sH', 'this.frame=t;this.sequence=0;let a=sH'],
    ['post(t){this.frame?.contentWindow?.postMessage(t,"*")}', 'post(t){this.frame?.contentWindow?.postMessage({...t,instance:this.frame.dataset.instance,sequence:++this.sequence},"*")}'],
  ] as const;
  for (const [before, after] of hooks) {
    if (!document.includes(before)) throw new Error('Missing OM widget channel hook');
    document = document.replace(before, after);
  }
  return document;
}
