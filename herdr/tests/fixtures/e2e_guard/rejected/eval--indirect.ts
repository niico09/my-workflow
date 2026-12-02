import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  expect((0, eval)('1 + 1')).toBe(2);
});
