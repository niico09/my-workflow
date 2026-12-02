import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const run = (() => 1)['constructor']('return 1');
  expect(run()).toBe(1);
});
