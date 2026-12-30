import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import fixture from '../../docs/api/course-recommendation.examples.json';
import { readExtensionChoice } from '../src/api/courseRecommendations';
import CourseExtensionDialog from '../src/components/CourseExtensionDialog.vue';
import { openExtensionCourse } from '../src/lessons/courseExtensionNavigation';

const course = '00000000-0000-0000-0000-000000000102';
const release = '00000000-0000-0000-0000-000000000103';
const version = 'f'.repeat(64);
const scope = { course, version, key: 'deadlock-detection' };
const source = fixture.extensions['deadlock-detection'];
const details = { extension_key: scope.key, title: source.title, relation: source.relation, outcome: source.outcome };
const shared = { kind: 'shared', course_id: release, course_version: version, node_id: 'linked-list-insertion' };
const existing = { ...details, kind: 'open_existing', target: shared };
const proposal = { ...details, kind: 'propose_generation', goal: '比较检测和解除死锁的方法。' };

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
afterEach(() => vi.unstubAllGlobals());

it('requires a new explicit choice if the existing course disappears during confirmation', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(existing))
    .mockResolvedValueOnce(Response.json(proposal))
    .mockResolvedValueOnce(Response.json(proposal));
  vi.stubGlobal('fetch', fetch);
  const proceed = vi.fn().mockResolvedValue(undefined);
  const page = mount(CourseExtensionDialog, { props: { scope, title: source.title, proceed, allowGeneration: true } });
  try {
    await flushPromises();
    const intoCourse = page.findAll('button').find(button => button.text() === '进入课堂')!;
    await intoCourse.trigger('click');
    await flushPromises();
    expect(proceed).not.toHaveBeenCalled();
    expect(page.text()).toContain('课程选项已更新');
    const generate = page.findAll('button').find(button => button.text() === '生成课程')!;
    await generate.trigger('click');
    await flushPromises();
    expect(proceed).toHaveBeenCalledTimes(1);
    expect(proceed.mock.calls[0]?.[0]).toMatchObject({ kind: 'propose_generation', goal: proposal.goal });
    expect(fetch.mock.calls.every(([, options]) => !options.method || options.method === 'GET')).toBe(true);
  } finally {
    page.unmount();
  }
});

it('aborts the choice query on cancel and ignores its late response', async () => {
  let releaseResponse!: (value: Response) => void;
  const fetch = vi.fn(() => new Promise<Response>(resolve => { releaseResponse = resolve; }));
  vi.stubGlobal('fetch', fetch);
  const proceed = vi.fn();
  const page = mount(CourseExtensionDialog, { props: { scope, title: source.title, proceed } });
  await page.get('dialog').trigger('cancel');
  releaseResponse(Response.json(proposal));
  await flushPromises();
  expect(page.emitted('close')).toHaveLength(1);
  expect(page.text()).not.toContain('生成课程');
  expect(proceed).not.toHaveBeenCalled();
  page.unmount();
});

it('opens shared material at the bound node and refuses a mismatched position', async () => {
  const position = { ...details, kind: 'resume_existing', target: shared,
    position: { kind: 'handout', anchor: shared.node_id },
  };
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(Response.json(position))
    .mockResolvedValueOnce(Response.json({ ...position, position: { kind: 'handout', anchor: 'array' } })));
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', name: 'home', component: { template: '<div />' } },
    { path: '/catalog', name: 'catalog', component: { template: '<div />' } },
  ] });
  await router.push('/');
  const signal = new AbortController().signal;
  const option = await readExtensionChoice(scope, signal);
  if (option.kind !== 'resume_existing') throw new Error('Expected a verified shared resume target');
  await openExtensionCourse(router, option, signal);
  expect(router.currentRoute.value.query).toEqual({
    release, course_version: version, anchor: shared.node_id,
  });
  await expect(readExtensionChoice(scope, signal)).rejects.toMatchObject({ code: 'INVALID_RECOMMENDATION_RESPONSE' });
});
