import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const f = new Function('return 1');
  expect(f()).toBe(1);
});
