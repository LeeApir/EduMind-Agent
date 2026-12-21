import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, test, vi } from 'vitest';
import CourseHandout from '../src/components/CourseHandout.vue';

const props = { course: 'a', owner: 'u', title: '课堂' };
afterEach(() => vi.unstubAllGlobals());

test('renders draft as text and separates reflection disclosures from chapters', async () => {
  const value = {
    course_id: 'a', status: 'ready',
    draft: {
      version: 'edumind.course-handout.v1',
      core: [{ title: '知识', paragraphs: ['<img src=x>'], outlineIds: ['s'] }],
      cases: [], reading: [], summary: '小结',
      reflection: { question: '如何应用？', hint: '提示', analysis: '分析' },
    },
  };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(value)));
  const wrapper = mount(CourseHandout, { props });
  await flushPromises();
  expect(wrapper.findAll('h2').map(h => h.text())).toEqual(['一、核心知识', '二、详细案例', '三、小结与思考']);
  expect(wrapper.find('img').exists()).toBe(false);
  expect(wrapper.text()).toContain('<img src=x>');
  expect(wrapper.findAll('details')).toHaveLength(2);
  expect(wrapper.text()).not.toContain('拓展阅读');
  wrapper.unmount();
});

test('rejects another course draft', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ course_id: 'b', status: 'failed', draft: null })));
  const wrapper = mount(CourseHandout, { props });
  await flushPromises();
  expect(wrapper.text()).toContain('无法读取讲义');
  wrapper.unmount();
});
