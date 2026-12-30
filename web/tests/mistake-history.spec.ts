import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import examples from '../../docs/api/quiz-followup.examples.json';
import type { MistakeEntry } from '../src/api/mistakes';
import MistakeBook from '../src/components/MistakeBook.vue';
import MistakeBookmark from '../src/components/MistakeBookmark.vue';
import MistakeDetail from '../src/components/MistakeDetail.vue';

const original = '/api/mistakes/submission0/q0_1/original';
const variant = '/api/mistakes/submission0/q0_1/variant';
const essay = '/api/mistakes/submission1/q1_4/original';
const bookmark = '/api/courses/banker/basic-quiz/submissions/submission1/items/q1_4/bookmark';

function sample(path: string, method = 'GET', pick = 0) {
  return examples.filter(item => item.status === 200 && item.path === path && item.method === method)[pick]!.response;
}

function entry(path: string, pick = 0) {
  return (sample(path, 'GET', pick) as { entry: MistakeEntry }).entry;
}

function session(owner = 'studentA') {
  return Response.json({ user: { id: owner, is_guest: false }, csrf_token: 'test-csrf' });
}

function buttons(wrapper: VueWrapper, label: string) {
  return wrapper.findAll('button').filter(button => button.text() === label);
}

enableAutoUnmount(afterEach);
afterEach(() => vi.unstubAllGlobals());

it('opens a result inline, clears answers during redo and returns with the same course and focus', async () => {
  const history = sample(original);
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample('/api/mistakes')))
    .mockResolvedValueOnce(Response.json(history))
    .mockResolvedValueOnce(Response.json(sample(original + '/redo')))
    .mockResolvedValueOnce(Response.json(sample(original + '/redo')))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json(sample(original + '/redo', 'POST')));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' }, attachTo: document.body, slots: { variant: '加练插槽' } });
  await flushPromises();
  await book.get('select').setValue('stack');
  await book.get('.mistake-question').trigger('click');
  await flushPromises();
  expect(book.text()).toContain('栈顶是最后压入的 B。');
  expect(book.text()).toContain('加练插槽');
  await buttons(book, '重新作答')[0]!.trigger('click');
  await flushPromises();
  expect(book.find('.mistake-explanation').exists()).toBe(false);
  expect(book.get('input[type="radio"]').element.checked).toBe(false);
  expect(document.activeElement?.textContent?.trim()).toBe('重新作答');
  await book.get('input[type="radio"]').setValue(true);
  await buttons(book, '返回复盘')[0]!.trigger('click');
  expect(book.text()).toContain('栈顶是最后压入的 B。');
  await buttons(book, '重新作答')[0]!.trigger('click');
  await flushPromises();
  expect(book.get('input[type="radio"]').element.checked).toBe(false);
  await book.get('input[type="radio"]').setValue(true);
  const submit = book.get('form button[type="submit"]').element;
  submit.click();
  submit.click();
  await flushPromises();
  expect(book.get('select').element.value).toBe('stack');
  expect(book.get('.mistake-question').attributes('aria-expanded')).toBe('true');
  expect(document.activeElement?.textContent?.trim()).toBe('作答复盘');
  await buttons(book, '历次记录')[0]!.trigger('click');
  expect(book.findAll('.mistake-history > li')).toHaveLength(2);
  expect(fetch.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(1);
});

it('reconciles an uncertain variant redo before reusing the same key and actual question ID', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample(variant)))
    .mockResolvedValueOnce(Response.json(sample(variant + '/redo')))
    .mockResolvedValueOnce(session())
    .mockRejectedValueOnce(new TypeError('lost response'))
    .mockResolvedValueOnce(Response.json(sample(variant, 'GET', 1)))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json(sample(variant + '/redo', 'POST')));
  vi.stubGlobal('fetch', fetch);
  const detail = mount(MistakeDetail, { props: { owner: 'studentA', entry: entry(variant) }, slots: { variant: '加练插槽' } });
  await flushPromises();
  expect(detail.text()).not.toContain('加练插槽');
  await buttons(detail, '重新作答')[0]!.trigger('click');
  await flushPromises();
  await detail.findAll('input')[1]!.setValue(true);
  await detail.get('form').trigger('submit');
  await flushPromises();
  expect(detail.text()).toContain('操作结果尚未确认');
  expect(detail.find('.mistake-explanation').exists()).toBe(false);
  await buttons(detail, '重试本次提交')[0]!.trigger('click');
  await flushPromises();
  expect(detail.text()).toContain('正确');
  expect(fetch.mock.calls[3]![1].body).toBe(fetch.mock.calls[6]![1].body);
  expect(fetch.mock.calls[3]![1].headers['Idempotency-Key']).toBe(fetch.mock.calls[6]![1].headers['Idempotency-Key']);
  expect(JSON.parse(fetch.mock.calls[3]![1].body).answer.question_id).toBe('n7');
});

it('reads a consolidation conflict and lets the learner choose to undo the latest state', async () => {
  const consolidated = entry(original, 1);
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample(original)))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json({ code: 'REVISION_CONFLICT' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(sample(original, 'GET', 1)))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json({ ...consolidated, revision: 4, consolidated: false }));
  vi.stubGlobal('fetch', fetch);
  const detail = mount(MistakeDetail, { props: { owner: 'studentA', entry: entry(original) } });
  await flushPromises();
  await buttons(detail, '标记已巩固')[0]!.trigger('click');
  await flushPromises();
  expect(detail.text()).toContain('记录已更新');
  expect(fetch.mock.calls[3]![0]).toBe(original);
  await buttons(detail, '撤销已巩固')[0]!.trigger('click');
  await flushPromises();
  expect(JSON.parse(fetch.mock.calls[5]![1].body)).toMatchObject({ revision: 3, consolidated: false });
  expect(detail.text()).toContain('已移回待巩固');
});

it('keeps an essay attempt as self-review and saves a bookmark once', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(session('studentB'))
    .mockResolvedValueOnce(Response.json(sample(bookmark, 'POST')))
    .mockResolvedValueOnce(Response.json(sample(essay)))
    .mockResolvedValueOnce(Response.json(sample(essay + '/redo')))
    .mockResolvedValueOnce(session('studentB'))
    .mockResolvedValueOnce(Response.json(sample(essay + '/redo', 'POST')));
  vi.stubGlobal('fetch', fetch);
  const save = mount(MistakeBookmark, { props: { owner: 'studentB', source: entry(essay) } });
  save.get('button').element.click();
  save.get('button').element.click();
  await flushPromises();
  expect(save.text()).toContain('已收藏到错题本');
  expect(save.emitted('bookmarked')).toHaveLength(1);
  const detail = mount(MistakeDetail, { props: { owner: 'studentB', entry: entry(essay) } });
  await flushPromises();
  expect(detail.text()).toContain('参考答案');
  await buttons(detail, '重新作答')[0]!.trigger('click');
  await flushPromises();
  await detail.get('textarea').setValue('模拟完成的进程会释放已分配资源，供其他进程继续使用。');
  await detail.get('form').trigger('submit');
  await flushPromises();
  expect(detail.text()).toContain('待自评');
  expect(detail.text()).not.toContain('正确答案');
  expect(fetch.mock.calls.filter(([url]) => url === bookmark)).toHaveLength(1);
});

it('requires a successful reread before writes after a revision conflict', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample(original)))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json({ code: 'REVISION_CONFLICT' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ code: 'UNAVAILABLE' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json(sample(original, 'GET', 1)));
  vi.stubGlobal('fetch', fetch);
  const detail = mount(MistakeDetail, { props: { owner: 'studentA', entry: entry(original) } });
  await flushPromises();
  await buttons(detail, '标记已巩固')[0]!.trigger('click');
  await flushPromises();
  expect(buttons(detail, '标记已巩固')[0]!.element.disabled).toBe(true);
  expect(buttons(detail, '重新作答')[0]!.element.disabled).toBe(true);
  await buttons(detail, '重新读取')[0]!.trigger('click');
  await flushPromises();
  expect(buttons(detail, '撤销已巩固')[0]!.element.disabled).toBe(false);
  expect(buttons(detail, '重新作答')[0]!.element.disabled).toBe(false);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});

it('cancels a pending command on account switch even if the old session response arrives', async () => {
  let finishIdentity!: (response: Response) => void;
  const identity = new Promise<Response>(resolve => { finishIdentity = resolve; });
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample('/api/mistakes')))
    .mockResolvedValueOnce(Response.json(sample(original)))
    .mockReturnValueOnce(identity)
    .mockResolvedValueOnce(Response.json({ groups: [] }));
  vi.stubGlobal('fetch', fetch);
  const book = mount(MistakeBook, { props: { owner: 'studentA' } });
  await flushPromises();
  await book.get('.mistake-question').trigger('click');
  await flushPromises();
  await buttons(book, '标记已巩固')[0]!.trigger('click');
  expect(fetch.mock.calls[2]![0]).toBe('/api/auth/session');
  await book.setProps({ owner: 'studentB' });
  await flushPromises();
  finishIdentity(session());
  await flushPromises();
  expect(book.text()).toContain('没有待巩固的错题');
  expect(book.text()).not.toContain('栈顶是最后压入的 B。');
  expect(fetch.mock.calls[2]![1].signal.aborted).toBe(true);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0);
});

it('keeps a newer entry state after confirming an older consolidation receipt', async () => {
  const newest = sample(original, 'GET', 1) as { entry: MistakeEntry };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(sample(original)))
    .mockResolvedValueOnce(session())
    .mockRejectedValueOnce(new TypeError('lost response'))
    .mockResolvedValueOnce(Response.json({ ...newest, entry: { ...newest.entry, consolidated: false } }))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(Response.json({ ...entry(original), revision: 2, consolidated: true }));
  vi.stubGlobal('fetch', fetch);
  const detail = mount(MistakeDetail, { props: { owner: 'studentA', entry: entry(original) } });
  await flushPromises();
  await buttons(detail, '标记已巩固')[0]!.trigger('click');
  await flushPromises();
  await buttons(detail, '重试本次标记')[0]!.trigger('click');
  await flushPromises();
  expect(fetch.mock.calls[2]![1].headers['Idempotency-Key']).toBe(fetch.mock.calls[5]![1].headers['Idempotency-Key']);
  expect(detail.text()).toContain('当前展示最新记录');
  expect(buttons(detail, '标记已巩固')).toHaveLength(1);
  expect(buttons(detail, '撤销已巩固')).toHaveLength(0);
});
