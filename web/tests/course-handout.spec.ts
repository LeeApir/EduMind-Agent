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

test('late admitted scene fills one case, without cross-course or unverified HTML evidence', async () => {
  const value = { course_id: 'a', status: 'ready', draft: {
    version: 'edumind.course-handout.v1', core: [{ title: '原理', paragraphs: ['正文'], outlineIds: ['s'] }],
    cases: [{ outlineId: 's', question: '检查顺序' }], reading: [], summary: '小结',
    reflection: { question: '应用', hint: '提示', analysis: '分析' },
  } };
  const fetch = vi.fn().mockResolvedValue(Response.json(value));
  vi.stubGlobal('fetch', fetch);
  const wrapper = mount(CourseHandout, { props });
  await flushPromises();
  expect(wrapper.text()).toContain('正在准备课堂材料');
  const scene = { id: 'actual', title: '例', stageId: 'a', type: 'interactive' as const, order: 1, outlineId: 's',
    actions: [], content: { type: 'interactive' as const, widgetType: 'code' as const,
      data: { kind: 'head_insertion' as const, values: [3, 5] } } };
  const artifact = { title: '例', language_directive: '中文',
    outlines: [{ id: 's', title: '例', order: 1, type: 'interactive', widget_type: 'code' }], scenes: [scene] };
  await wrapper.setProps({ artifact: { ...artifact, scenes: [{ ...scene, stageId: 'b' }] } });
  expect(wrapper.text()).not.toContain('5 → 3');
  await wrapper.setProps({ artifact });
  await wrapper.setProps({ artifact: { ...artifact } });
  expect(wrapper.text().match(/5 → 3 → NULL/g)).toHaveLength(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});

test('native HTML contributes no script or fabricated comparison', async () => {
  const { caseFor } = await import('../src/lessons/handoutCases');
  const example = caseFor('a', { title: '仿真', language_directive: '中文',
    outlines: [{ id: 'x', title: '例', type: 'interactive', order: 1, widget_type: 'simulation' }],
    scenes: [{ id: 's', title: '例', stageId: 'a', type: 'interactive', order: 1, outlineId: 'x', actions: [],
      content: { type: 'interactive', widgetType: 'simulation', data: { kind: 'simulation_html',
        html: '<script>fakeResult()</script>', targets: [], eventHashes: [], variables: [] } } }],
  }, 'x');
  expect(example?.blocks[0]?.text).toContain('没有可核对');
  expect(JSON.stringify(example)).not.toContain('fakeResult');
});

test('distinguishes the returned pointer from an earlier data assignment', async () => {
  const { caseFor } = await import('../src/lessons/handoutCases');
  const example = caseFor('a', { title: '函数', language_directive: '中文',
    outlines: [{ id: 'x', title: '例', type: 'slide', order: 1 }],
    scenes: [{ id: 's', title: '例', stageId: 'a', type: 'slide', order: 1, outlineId: 'x', actions: [],
      content: { type: 'slide', canvas: { elements: [{ type: 'code', id: 'e', lines: [
        { content: 'Node* add(Node* root, int val) { n->data = val; n->next = root; // link' },
        { content: 'return n; }' }, { content: 'root = add(root, 2);' },
      ] }] } } }],
  }, 'x');
  expect(example?.blocks.at(-1)?.text).toContain('调用处用返回值更新 root');
});

test('native cases preserve ordered partial teacher settings and never infer script results', async () => {
  const { caseFor } = await import('../src/lessons/handoutCases');
  const example = caseFor('a', { title: '仿真', language_directive: '中文',
    outlines: [{ id: 'x', title: '例', type: 'interactive', order: 1, widget_type: 'simulation' }],
    scenes: [{ id: 's', title: '例', stageId: 'a', type: 'interactive', order: 1, outlineId: 'x',
      actions: [
        { type: 'widget_setState', id: 'size', state: { size: 64 } },
        { type: 'widget_setState', id: 'bad', state: { mode: 'thread', size: 99 } },
        { type: 'speech', id: 'comment', text: '999 ns' },
        { type: 'widget_setState', id: 'choice', state: { mode: 'thread' } },
      ], content: { type: 'interactive', widgetType: 'simulation', data: { kind: 'simulation_html',
        html: '<script>show(2400)</script>', targets: [], eventHashes: [], variables: [
          { name: 'size', label: '共享量', min: 0, max: 64, unit: 'KB', default: 4 },
          { name: 'mode', label: '模式', default: 'process', options: [
            { value: 'process', label: '进程' }, { value: 'thread', label: '线程' },
          ] },
        ] } } }],
  }, 'x');
  expect(example?.blocks).toEqual([
    { source: 'data.variables', text: '初始条件：共享量 4 KB，模式 进程' },
    { source: 'size', text: '教师演示 1：共享量 64 KB，模式 进程' },
    { source: 'choice', text: '教师演示 2：共享量 64 KB，模式 线程' },
    { source: 'data', text: expect.stringContaining('没有可核对的结构化计算结果') },
  ]);
});

test.each([
  ['JSON_PARSE', '没有识别出'],
  ['JSON_REPAIR', '无法自动修复'],
  ['DRAFT_STRUCTURE', '内容缺失'],
  ['CORE_MAPPING', '本课大纲'],
  ['CASE_MAPPING', '讲义案例'],
  ['OUTPUT_TRUNCATED', '生成就中断'],
  ['INVALID_DRAFT', '未通过检查'],
])('explains %s and waits for a manual handout retry', async (error, message) => {
  const fetch = vi.fn().mockResolvedValue(Response.json({
    course_id: 'a', status: 'failed', retry_available: true, error, draft: null,
  }));
  vi.stubGlobal('fetch', fetch);
  const wrapper = mount(CourseHandout, { props });
  await flushPromises();
  expect(wrapper.text()).toContain(message);
  expect(wrapper.text()).toContain('重试讲义');
  expect(wrapper.text()).toContain('重试只生成讲义');
  expect(wrapper.text()).not.toMatch(/额度|字节|次请求/);
  expect(wrapper.text()).not.toContain(error);
  expect(fetch).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});
