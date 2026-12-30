import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import LocalEdition from '../src/components/LocalEdition.vue';

afterEach(() => vi.unstubAllGlobals());

it('opens an isolated shared copy and only submits explicit practice to its edition', async () => {
  const get = {
    artifact: { title: '共享课', scenes: [], outlines: [] },
    draft: { core: [], cases: [], reading: [] },
    questions: [
      { kind: 'multiple', prompt: '多选', options: [{ id: '0', label: '甲' }, { id: '1', label: '乙' }] },
      { kind: 'fill', prompt: '填空' },
    ],
  };
  const api = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => get })
    .mockResolvedValueOnce({ ok: true, json: async () => [
      { status: '正确', expected: '甲', explanation: '解析甲' },
      { status: '未作答', expected: '乙', explanation: '解析乙' },
    ] });
  vi.stubGlobal('fetch', api);
  const wrapper = mount(LocalEdition, { props: { release: 'edition' },
    global: { stubs: { CourseClassroomPlayer: true, CourseHandout: true } } });
  await flushPromises();
  await wrapper.findAll('nav button')[2].trigger('click');
  expect(wrapper.find('button[type=submit]').attributes('disabled')).toBeDefined();
  await wrapper.get('input').setValue(true);
  expect(wrapper.text()).not.toContain('解析甲');
  expect(api).toHaveBeenCalledTimes(1);
  await wrapper.get('form').trigger('submit');
  await flushPromises();
  expect(api).toHaveBeenCalledTimes(2);
  expect(api).toHaveBeenLastCalledWith('/api/local-editions/edition/submit',
    expect.objectContaining({ credentials: 'omit', method: 'POST', body: '[["0"],""]' }));
  expect(wrapper.text()).toContain('解析乙');
  await wrapper.get('footer button').trigger('click');
  expect(wrapper.find('.review').exists()).toBe(false);
  wrapper.unmount();
});
