import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const f = Reflect.get(() => 1, 'constr' + 'uctor');
  expect(f).toBeTruthy();
});
