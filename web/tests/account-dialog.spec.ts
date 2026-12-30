import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import AccountDialog from '../src/components/AccountDialog.vue';

const open = () => mount(AccountDialog, {
  attachTo: document.body, props: { busy: false, error: '', reason: '登录后生成课程' },
});
const password = '😀'.repeat(15);

it('checks both secrets locally, focuses the first error and sends only account credentials', async () => {
  const w = open();
  await w.get('.tabs button:last-child').trigger('click');
  const submit = () => w.get('form').trigger('submit');
  await submit();
  expect(document.activeElement).toBe(w.get('#account-identifier').element);
  await w.get('#account-identifier').setValue('Lee');
  for (const length of [14, 129]) {
    await w.get('#account-password').setValue('😀'.repeat(length));
    await submit();
    expect(document.activeElement).toBe(w.get('#account-password').element);
    expect(w.text()).toContain('15–128');
  }
  await w.get('#account-password').setValue(password);
  await w.get('#account-confirmation').setValue('different');
  await submit();
  expect(document.activeElement).toBe(w.get('#account-confirmation').element);
  expect(w.text()).toContain('两次输入的密码不一致');
  expect(w.emitted('submit')).toBeUndefined();
  await w.get('#account-confirmation').setValue(password);
  await submit();
  await w.setProps({ busy: true });
  await submit();
  await w.get('dialog').trigger('cancel');
  expect(w.emitted('close')).toBeUndefined();
  expect(w.emitted('submit')).toEqual([['register', { identifier: 'Lee', password, remember_me: false }]]);
  w.unmount();
});

it('resets secrets, visibility and errors but keeps identity and remember choice across tabs', async () => {
  const w = open();
  await w.get('#account-identifier').setValue('Lee');
  await w.get('[type=checkbox]').setValue(true);
  await w.get('.tabs button:last-child').trigger('click');
  await w.get('#account-password').setValue(password);
  await w.get('#account-confirmation').setValue(password);
  await w.get('[aria-label=显示确认密码]').trigger('click');
  expect(w.get('#account-confirmation').attributes('type')).toBe('text');
  expect(w.get('#account-password').attributes('type')).toBe('password');
  await w.get('[aria-label=显示密码]').trigger('click');
  await w.setProps({ error: '该标识已被使用' });
  expect(w.get('[role=alert]').text()).toContain('该标识已被使用');
  await w.get('.tabs button:first-child').trigger('click');
  expect(w.find('[role=alert]').exists()).toBe(false);
  expect(w.find('#account-confirmation').exists()).toBe(false);
  expect(w.get<HTMLInputElement>('#account-password').element.value).toBe('');
  await w.get('#account-password').setValue(password);
  await w.get('form').trigger('submit');
  expect(w.emitted('submit')).toEqual([['login', { identifier: 'Lee', password, remember_me: true }]]);
  await w.get('.tabs button:last-child').trigger('click');
  expect(w.findAll('input[type=password]').map(i => (i.element as HTMLInputElement).value)).toEqual(['', '']);
  w.unmount();
});
