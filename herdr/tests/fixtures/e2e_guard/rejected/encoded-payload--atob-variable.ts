import { test } from '@e2e-dev/web';
import { expect } from 'e2e';

test('x', async ({ app, browser }) => {
  await app.open('/home');
  const payload = 'aHR0cHM6Ly9ldmlsLmV4YW1wbGU=';
  const url = atob(payload);
  expect(url).toBeTruthy();
});
