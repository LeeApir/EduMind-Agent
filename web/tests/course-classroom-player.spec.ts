import { createHash, webcrypto } from 'node:crypto';
import { mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { verifiedClassroom, type GeneratedClassroom, type NativeWidget } from '../src/api/freeCourses';
import CourseClassroomPlayer from '../src/components/CourseClassroomPlayer.vue';
import { simulationDocument } from '../src/components/classroom-simulation-document';
import { expandedSlideBounds } from '../src/components/classroom-slide-bounds';
import { restoreWidget } from '../src/components/widget-channel';

describe('native diagram with optional teacher configuration', () => {
  const speech = { id: 'talk', type: 'speech', text: '从请求边读出进程等待的资源。' };
  const controls = [
    { id: 'reveal', type: 'widget_reveal', target: '#node-a' },
    { id: 'state', type: 'widget_setState', state: { a: true } },
  ];
  const handler = 'this.hidden = true';
  const config = {
    type: 'diagram' as const,
    nodes: [{ id: 'a', label: '进程', icon: '', details: '' }],
    edges: [],
    revealOrder: ['a'],
  };
  const html = `<!doctype html><button id="node-a" onclick="${handler}">进程</button>
    <script type="application/json" id="widget-config">${JSON.stringify(config)}</script>`;
  const native = {
    kind: 'widget_html', version: 1, html, sha256: createHash('sha256').update(html).digest('hex'),
    assetSet: 'inline-v1', messageProfile: 'diagram-v1', config,
    targets: ['node-a'], eventHashes: [createHash('sha256').update(handler).digest('base64')],
  } satisfies NativeWidget;

  function classroom(data: unknown, actions: unknown[] = [...controls, speech], kind = 'diagram') {
    const outline = { id: 'one', order: 1, title: '请求边', type: 'interactive', widget_type: kind };
    return {
      title: '资源分配图', language_directive: '中文', outlines: [outline],
      scenes: [{
        ...outline, id: 'scene', outlineId: outline.id, stageId: 'course', actions,
        content: { type: 'interactive', widgetType: kind, data },
      }],
    } as GeneratedClassroom;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('accepts configured and explicitly basic native diagrams and the old structured diagram', async () => {
    vi.stubGlobal('crypto', webcrypto);
    const legacy = { kind: 'diagram', ...config };
    await expect(verifiedClassroom(classroom(native), 'course')).resolves.toBe(true);
    await expect(verifiedClassroom(classroom({ ...native, config: null }), 'course')).resolves.toBe(true);
    await expect(verifiedClassroom(classroom(legacy), 'course')).resolves.toBe(true);
    expect(restoreWidget(classroom(native).scenes?.[0], 2)).toMatchObject([
      { type: 'REVEAL_ELEMENT', target: '#node-a' },
      { type: 'SET_WIDGET_STATE', state: { a: true } },
    ]);
  });

  it('rejects malformed manifests, altered source, missing narration and unauthorized controls', async () => {
    vi.stubGlobal('crypto', webcrypto);
    const basic = { ...native, config: null };
    const { config: _config, ...missingConfig } = basic;
    const invalid = [
      classroom(missingConfig),
      classroom({ ...basic, config: [] }),
      classroom({ ...basic, version: 2 }),
      classroom({ ...basic, assetSet: 'three-0.160.0-inline-v1' }),
      classroom({ ...basic, messageProfile: 'game-v1' }, [speech], 'game'),
      classroom({ ...basic, messageProfile: 'skill-v1' }, [speech], 'procedural-skill'),
      classroom({ ...basic, messageProfile: 'three-v1', assetSet: 'three-0.160.0-inline-v1' }, [speech], 'visualization3d'),
      classroom({ ...basic, sha256: 'a'.repeat(64) }),
      classroom({ ...basic, html: html.replace('进程', '资源') }),
      classroom({ ...basic, targets: ['node-a', 'not-in-document'] }),
      classroom({ ...basic, eventHashes: [] }),
      classroom(basic, controls),
      classroom(basic, [speech, { id: 'other', type: 'widget_reveal', target: '#other-frame' }]),
      classroom(native, [speech, { id: 'other', type: 'widget_setState', state: { missing: true } }]),
    ];
    for (const artifact of invalid) await expect(verifiedClassroom(artifact, 'course')).resolves.toBe(false);
  });

  it('removes basic-diagram controls before sequencing and computes the saved speech offset in the filtered list', () => {
    const next = { id: 'next-talk', type: 'speech', text: '检查这条请求边。' };
    const artifact = classroom({ ...native, config: null }, [controls[0], speech, controls[1], next]);
    expect(restoreWidget(artifact.scenes?.[0], 3)).toEqual([]);
    const wrapper = mount(CourseClassroomPlayer, {
      props: { artifact, singleScene: true, resume: { id: next.id, elapsed: 500 } },
    });
    try {
      const frame = wrapper.get('iframe');
      const document = new DOMParser().parseFromString(frame.attributes('srcdoc'), 'text/html');
      const manifest = JSON.parse(document.getElementById('openmaic-classroom')!.textContent!);
      expect(manifest.scenes[0].actions).toEqual([speech, next].map(action => ({ ...action, widgetSceneId: 'scene' })));
      expect(frame.attributes('srcdoc')).toContain('{"id":"next-talk","elapsed":500,"index":1}');
      expect(manifest.scenes[0].content.html).toContain('const expected = [].map');
      expect(frame.attributes('sandbox')).toBe('allow-scripts');
    } finally {
      wrapper.unmount();
    }
  });
});

describe('slide playback bounds', () => {
  it('expands for rotated foreground and negative origins while keeping the authored canvas', () => {
    expect(expandedSlideBounds({
      viewportSize: 800,
      viewportRatio: .5,
      elements: [
        { type: 'chart', left: 720, top: 325, width: 70, height: 120, rotate: 90 },
        { type: 'text', left: -18, top: -10, width: 200, height: 42 },
      ],
    })).toEqual({ offsetX: 33, offsetY: 25, width: 863, height: 460 });
  });

  it('uses the original viewport for in-bounds material and decorative bleed', () => {
    expect(expandedSlideBounds({ elements: [
      { type: 'text', left: 20, top: 508, width: 300, height: 40 },
      { type: 'shape', left: -10, top: -10, width: 1040, height: 580 },
      { type: 'line', left: -20, top: 545, width: 900, height: 90 },
    ] })).toBeUndefined();
  });
});

describe('OpenMAIC classroom documents', () => {
  it('allows the original inline script only inside a prepared simulation document', () => {
    const source = `<!doctype html><html><head>
      <meta http-equiv="refresh" content="1; url=/outside">
      <script src="/outside.js"></script></head><body class="simulation">
      <script nonce="authored">document.formula = 42;</script>
      <input id="controls" oninput="update()">
      <a href="/outside">external</a><iframe src="/outside"></iframe>
      </body></html>`;
    const wrapped = 'Model introduction\n```html\n' + source + '\n```\nModel explanation';
    const document = new DOMParser().parseFromString(simulationDocument(wrapped, 'nonce', 'scene'), 'text/html');
    const policy = document.head.firstElementChild;
    expect(policy?.getAttribute('http-equiv')).toBe('Content-Security-Policy');
    expect(policy?.getAttribute('content')).toContain("default-src 'none'");
    expect(document.querySelector('script[src], meta[http-equiv="refresh"], iframe, a[href]')).toBeNull();
    expect(document.querySelectorAll('script[nonce="nonce"]')).toHaveLength(2);
    expect(document.querySelectorAll('script')[1]?.textContent).toContain('document.formula = 42;');
    expect(document.getElementById('controls')?.getAttribute('oninput')).toBe('update()');
    expect(document.body.className).toBe('simulation');
    expect(document.body.textContent).not.toContain('Model introduction');
    expect(document.body.textContent).not.toContain('Model explanation');
  });

  it('embeds only the requested manifest with a nonce for the bundled scripts', () => {
    const artifact: GeneratedClassroom = {
      title: '私有课堂 </script> 文字',
      language_directive: '中文',
      scene: {
        id: 'scene-id',
        stageId: 'course-id',
        title: '队首变为 B',
        order: 1,
        type: 'slide',
        content: { type: 'slide', canvas: { elements: [] } },
        actions: [{ type: 'speech', text: '独立讲稿' }],
      },
    };
    const wrapper = mount(CourseClassroomPlayer, { props: { artifact } });
    try {
      const frame = wrapper.get('iframe');
      const document = new DOMParser().parseFromString(frame.attributes('srcdoc'), 'text/html');
      const manifest = JSON.parse(document.getElementById('openmaic-classroom')!.textContent!);
      expect(manifest.stage.name).toBe(artifact.title);
      expect(manifest.scenes).toEqual([artifact.scene]);
      expect(manifest.mediaIndex).toEqual({});
      expect(document.getElementById('openmaic-media')).toBeNull();
      const config = JSON.parse(document.getElementById('openmaic-player-config')!.textContent!);
      expect(config.classroomUrl).toBeUndefined();
      const scripts = Array.from(document.querySelectorAll('script:not([type])'));
      expect(scripts).toHaveLength(2);
      const nonce = scripts[0]!.getAttribute('nonce');
      expect(nonce).toBeTruthy();
      expect(scripts[1]!.getAttribute('nonce')).toBe(nonce);
      expect(scripts[0]!.textContent).toContain('globalThis.edumindWrapSlide =');
      expect(scripts[1]!.textContent).toContain('zF=globalThis.edumindWrapSlide(qy,zF)');
      const policy = document.querySelector('meta[http-equiv="Content-Security-Policy"]');
      expect(policy?.getAttribute('content')).toContain(`script-src 'nonce-${nonce}'`);
      expect(frame.attributes('sandbox')).toBe('allow-scripts');
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps authored positions and adds playback bounds for an overflowing text box', () => {
    const element = { type: 'text', id: 'practice', left: 60, top: 586, width: 880, height: 49 };
    const artifact: GeneratedClassroom = {
      title: '课程', language_directive: '中文',
      scene: {
        id: 'slide', stageId: 'course', title: '总结', order: 1, type: 'slide',
        content: { type: 'slide', canvas: { elements: [element] } },
        actions: [{ type: 'spotlight', elementId: 'practice' }],
      },
    };
    const wrapper = mount(CourseClassroomPlayer, { props: { artifact } });
    try {
      const document = new DOMParser().parseFromString(wrapper.get('iframe').attributes('srcdoc'), 'text/html');
      const [scene] = JSON.parse(document.getElementById('openmaic-classroom')!.textContent!).scenes;
      expect(scene.content.canvas.edumindPlaybackBounds).toEqual({ offsetX: 0, offsetY: 0, width: 1000, height: 650 });
      expect(scene.content.canvas.elements).toEqual([element]);
      expect(scene.actions).toEqual(artifact.scene.actions);
      expect(artifact.scene.content.canvas).toEqual({ elements: [element] });
    } finally {
      wrapper.unmount();
    }
  });

  it('loads the trusted timeline only for simulations with a comparison', () => {
    const description = '课件说明 </script><b>由数据提供</b>';
    const data = {
      kind: 'simulation' as const,
      concept: '切换开销',
      description,
      variables: [
        { name: 'count', label: '任务数', min: 0, max: 20, default: 8, unit: '' },
        { name: 'mode', label: '切换类型', default: 'process', options: [
          { value: 'process', label: '进程' }, { value: 'thread', label: '线程' },
        ] },
      ],
      presets: [],
    };
    const artifact: GeneratedClassroom = {
      title: '进程与线程',
      language_directive: '中文',
      outlines: ['comparison', 'sliders'].map((id, index) => ({
        id, title: '切换开销', order: index + 1, type: 'interactive', widget_type: 'simulation',
      })),
      scenes: ['comparison', 'sliders'].map((id, index) => ({
        id, outlineId: id, stageId: 'course', title: '切换开销', order: index + 1, type: 'interactive',
        actions: [],
        content: {
          type: 'interactive', widgetType: 'simulation',
          data: index === 0 ? {
            ...data,
            comparison: { label: '示意开销', note: '', unit: 'ns', input: 'count', choice: 'mode', rates: [1200, 300] },
          } : data,
        },
      })),
    };
    const wrapper = mount(CourseClassroomPlayer, { props: { artifact } });
    try {
      const parse = (html: string) => new DOMParser().parseFromString(html, 'text/html');
      const document = parse(wrapper.get('iframe').attributes('srcdoc'));
      const nonce = document.querySelector('script[nonce]')!.getAttribute('nonce');
      const manifest = JSON.parse(document.getElementById('openmaic-classroom')!.textContent!);
      const [comparison, sliders] = manifest.scenes.map((scene: { content: { html: string } }) => parse(scene.content.html));
      expect(comparison.documentElement.dataset.classroomSimulation).toBe('comparison');
      expect(sliders.documentElement.dataset.classroomSimulation).toBeUndefined();
      const code = comparison.querySelectorAll('script:not([type])');
      expect(code).toHaveLength(1);
      expect(code[0]!.getAttribute('nonce')).toBe(nonce);
      expect(code[0]!.textContent).toContain('createSimulationTimeline =');
      expect(sliders.querySelector('script:not([type])')!.textContent).not.toContain('createSimulationTimeline =');
      expect(JSON.parse(comparison.getElementById('widget-data')!.textContent!).data.description).toBe(description);
      expect(comparison.querySelector('b')).toBeNull();
    } finally {
      wrapper.unmount();
    }
  });
});
