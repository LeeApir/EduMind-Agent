import { isBasicNativeDiagram, type ClassroomScene } from '../api/freeCourses';
import { restoredSimulation } from '../lessons/simulationStates';

const types = {
  widget_setState: 'SET_WIDGET_STATE', widget_annotation: 'ANNOTATE_ELEMENT',
  widget_highlight: 'HIGHLIGHT_ELEMENT', widget_reveal: 'REVEAL_ELEMENT',
};

export function playableActions(scene: ClassroomScene) {
  return isBasicNativeDiagram(scene)
    ? scene.actions.filter(action => (action as { type: string } | null)?.type === 'speech')
    : scene.actions;
}

function messages(scene: ClassroomScene, limit = scene.actions.length, restoring = false) {
  return playableActions(scene).slice(0, limit).flatMap(item => {
    const { type, id: _id, ...params } = item as { id: string; type: keyof typeof types };
    if (restoring && type !== 'widget_setState' && type !== 'widget_reveal') return [];
    return Object.hasOwn(types, type) ? [{ type: types[type], ...params, widgetSceneId: scene.id }] : [];
  });
}

export function restoreWidget(scene: ClassroomScene | undefined, index: number) {
  if (scene?.type !== 'interactive' || index <= 0 || isBasicNativeDiagram(scene)) return [];
  const simulation = restoredSimulation(scene, index);
  if (scene.content.data.kind !== 'widget_html') return simulation ? [simulation] : [];
  return messages(scene, index, true);
}

export function widgetGuard(scene: ClassroomScene, restored: object[]) {
  const three = scene.type === 'interactive' && scene.content.widgetType === 'visualization3d';
  const json = JSON.stringify([...messages(scene), ...restored]).replaceAll('<', '\\u003c');
  return `(() => {
    const expected = ${json}.map(item => JSON.stringify(item));
    const mount = '__EDUMIND_WIDGET_INSTANCE__';
    let failed = false;
    function reportFailure(event) {
      if (failed) return;
      failed = true;
      const reason = event?.type === 'edumind-three-lost' ? '三维渲染环境已失效'
        : event?.type === 'edumind-three-unavailable' ? 'WebGL 不可用或三维课件初始化失败' : undefined;
      parent.postMessage({ type: 'edumind:widget-error', instance: mount, ...(reason ? { reason } : {}) }, '*');
    }
    window.addEventListener('error', reportFailure);
    window.addEventListener('unhandledrejection', reportFailure);
    ${three ? `
    window.addEventListener('edumind-three-lost', reportFailure);
    window.addEventListener('edumind-three-unavailable', reportFailure);
    const timeout = setTimeout(() => reportFailure({ type: 'edumind-three-unavailable' }), 5000);
    window.addEventListener('edumind-three-rendered', () => { clearTimeout(timeout); }, { once: true });
    window.addEventListener('pagehide', () => clearTimeout(timeout), { once: true });
    ` : ''}
    let last = 0;
    window.addEventListener('message', event => {
      const { instance, sequence, ...payload } = event.data ?? {};
      let valid = false;
      try {
        valid = event.source === parent && instance === mount && sequence === last + 1 &&
          expected.includes(JSON.stringify(payload));
      } catch {}
      if (!valid) return event.stopImmediatePropagation();
      last = sequence;
      ${three ? `
      // Adapt the validated event in place. Both listener conventions receive
      // one delivery, with no new message or second sequence number.
      const { type, target, content } = payload;
      if (typeof target === 'string' && target.startsWith('#')) {
        const elementId = target.slice(1);
        event.data.action = type;
        event.data.payload = type === 'HIGHLIGHT_ELEMENT' ? { elementId, highlight: true }
          : type === 'ANNOTATE_ELEMENT' ? { elementId, text: content } : { elementId };
      }
      ` : ''}
    }, true);
  })();`;
}

// A new mount gets a fresh identity. OM clears its pending queue on detach.
export function bindWidgetChannel(document: string) {
  const hooks = [
    ['widgets:r}){let n=(0,qy.useRef)(null)', `widgets:r}){
      const [attempt,retry]=qy.useState(0);
      const [failed,setFailed]=qy.useState(null);
      const mount=qy.useMemo(()=>crypto.getRandomValues(new Uint32Array(4)).join("-"),[e,attempt]);
      let n=(0,qy.useRef)(null)`],
    ['f=>(r.attach(f),()=>r.attach(null)),[r]', `f=>{
      r.attach(f);
      function receive(event){
        const data=event.data;
        if(!f.isConnected || event.source!==f.contentWindow || data?.instance!==mount ||
          data.type!=="edumind:widget-error" || Object.keys(data).some(k=>!["type","instance","reason"].includes(k)))return;
        if(typeof edumindNotify==="function")edumindNotify("edumind:widget-error",data.reason==="三维渲染环境已失效"||data.reason==="WebGL 不可用或三维课件初始化失败"?{reason:data.reason}:{});
        else setFailed(mount);
      }
      window.addEventListener("message",receive);
      return ()=>{window.removeEventListener("message",receive);r.attach(null)};
    },[r,mount]`],
    ['children:(0,_m.jsx)("iframe",{ref:i,onLoad:', `children:failed===mount
      ? qy.createElement("div",{role:"alert",style:{padding:32}},
          "本幕互动课件运行出错。",
          qy.createElement("button",{onClick:()=>retry(attempt+1)},"重新加载课件"))
      :(0,_m.jsx)("iframe",{ref:i,onLoad:`],
    ['srcDoc:e,sandbox:uA', '"data-instance":mount,srcDoc:e.replace("__EDUMIND_WIDGET_INSTANCE__",mount),sandbox:uA'],
    ['this.frame=t;let a=sH', 'this.frame=t;this.sequence=0;let a=sH'],
    ['post(t){this.frame?.contentWindow?.postMessage(t,"*")}', `post(t){
      if(typeof edumindCodeAction === 'function' && edumindCodeAction(t))return;
      this.frame?.contentWindow?.postMessage({...t,instance:this.frame.dataset.instance,sequence:++this.sequence},"*")
    }`],
  ] as const;
  for (const [before, after] of hooks) {
    if (!document.includes(before)) throw new Error('Missing OM widget channel hook');
    document = document.replace(before, after);
  }
  return document;
}
