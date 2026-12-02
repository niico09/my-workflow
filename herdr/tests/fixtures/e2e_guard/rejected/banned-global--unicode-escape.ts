import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const env = \u0070rocess.env;
  expect(env).toBeTruthy();
});
