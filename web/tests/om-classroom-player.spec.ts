import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { OmClassroom } from '../src/api/freeCourses';
import OmClassroomPlayer from '../src/components/OmClassroomPlayer.vue';

describe('OpenMAIC classroom documents', () => {
  it('embeds only the requested manifest with a nonce for the bundled scripts', () => {
    const artifact: OmClassroom = {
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
    const wrapper = mount(OmClassroomPlayer, { props: { artifact } });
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
      const policy = document.querySelector('meta[http-equiv="Content-Security-Policy"]');
      expect(policy?.getAttribute('content')).toContain(`script-src 'nonce-${nonce}'`);
      expect(frame.attributes('sandbox')).toBe('allow-scripts');
    } finally {
      wrapper.unmount();
    }
  });
});
